"""Duel, robbery, promises ledger, and toxic horoscope handlers."""

from __future__ import annotations

import asyncio
import datetime
import html
import random
import time
from dataclasses import dataclass, field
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

from bot.config import Settings, is_root_user
from bot.db import Database
from bot.middleware import format_cooldown, normalize_command_name
from bot.handlers.court import (
    _build_jury_keyboard,
    _fetch_avatar_bytes,
    _unmute_after_vote,
    restore_chat_tag,
)

_BARRELS: dict[int, dict[str, object]] = {}
_TRANSFER_LAST: dict[tuple[int, int], float] = {}


def _wealth_rank(points: int) -> str:
    if points >= 1500:
        return "👑 Олигарх Трибунала"
    if points >= 600:
        return "💎 Магнат"
    if points >= 200:
        return "💼 Купец"
    if points >= 50:
        return "💵 Работяга"
    return "🪙 Бомж"


async def tick_powder_barrel(message: Message, db: Database) -> None:
    if not message.from_user or message.from_user.is_bot:
        return
    chat_id = message.chat.id
    barrel = _BARRELS.get(chat_id)
    if not barrel:
        return
    barrel["count"] = int(barrel["count"]) + 1
    barrel["pot"] = int(barrel["pot"]) + 18
    if int(barrel["count"]) < int(barrel["target"]):
        return

    _BARRELS.pop(chat_id, None)
    owner_id = int(barrel["owner_id"])
    owner_name = str(barrel["owner_name"])
    pot = int(barrel["pot"])
    victim = message.from_user
    v_name = _display_name(victim.username, victim.full_name)
    await db.adjust_points(chat_id, owner_id, pot)
    await db.set_curse(chat_id, victim.id, "wiretap", 3)
    try:
        await message.reply(
            f"💥 <b>БУМ! ПОРОХОВАЯ БОЧКА РВАНУЛА!</b>\n"
            f"🤡 {html.escape(v_name)} написал(а) 10-е сообщение и словил(а) <b>прослушку на 3 мин.</b>!\n"
            f"💰 Владелец бочки {html.escape(owner_name)} забирает весь банк: <b>+{pot} б.</b>!",
            parse_mode="HTML",
        )
    except Exception:
        pass
from bot.images import (
    generate_book_cover,
    generate_breaking_news,
    generate_fine_ticket,
    generate_passport_card,
    generate_resume_card,
    generate_tarot_card,
    generate_tombstone,
)
from bot.llm import TribunalBrain

router = Router(name="chaos")

DUEL_STAKE = 20
ROB_COOLDOWN_SEC = 300


@dataclass
class PendingDuel:
    duel_id: int
    chat_id: int
    challenger_id: int
    challenger_name: str
    target_id: int
    target_name: str
    stake: int = DUEL_STAKE
    message_id: Optional[int] = None


_DUEL_SEQ = 0
_PENDING_DUELS: dict[int, PendingDuel] = {}
_ROB_LAST: dict[tuple[int, int], float] = {}
_ROB_TARGET_LAST: dict[tuple[int, int], float] = {}
_FINE_TARGET_LAST: dict[tuple[int, int], float] = {}
_ROULETTE_LAST: dict[tuple[int, int], float] = {}
ROB_TARGET_COOLDOWN_SEC = 900
FINE_TARGET_COOLDOWN_SEC = 300
ROULETTE_COOLDOWN_SEC = 1800


def _display_name(username: Optional[str], full_name: Optional[str]) -> str:
    if username:
        return f"@{username}"
    return full_name or "Безымянный"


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


async def _resolve_target(
    message: Message, bot: Bot, db: Database
) -> Optional[tuple[int, str]]:
    chat_id = message.chat.id
    if message.reply_to_message and message.reply_to_message.from_user:
        u = message.reply_to_message.from_user
        await db.upsert_user(chat_id, u.id, u.username or "", u.full_name)
        return u.id, _display_name(u.username, u.full_name)

    args = (message.text or "").split()[1:]
    mentions = [a for a in args if a.startswith("@")]
    if mentions:
        return await db.get_user_by_username(chat_id, mentions[0])
    return None


async def _expire_duel(bot: Bot, duel_id: int) -> None:
    await asyncio.sleep(60)
    duel = _PENDING_DUELS.pop(duel_id, None)
    if not duel or not duel.message_id:
        return
    try:
        await bot.edit_message_text(
            chat_id=duel.chat_id,
            message_id=duel.message_id,
            text=(
                f"⚔️ Вызов от {html.escape(duel.challenger_name)} для "
                f"{html.escape(duel.target_name)} истёк — оппонент не явился на стрелу."
            ),
            parse_mode="HTML",
        )
    except Exception:
        pass


@router.message(Command("дуэль", "duel"))
async def cmd_duel(message: Message, bot: Bot, db: Database) -> None:
    global _DUEL_SEQ
    if not message.from_user:
        return

    chat_id = message.chat.id
    challenger = message.from_user
    ch_name = _display_name(challenger.username, challenger.full_name)
    await db.upsert_user(chat_id, challenger.id, challenger.username or "", challenger.full_name)

    target = await _resolve_target(message, bot, db)
    if not target:
        await message.reply(
            "⚔️ Реплайни <code>/дуэль</code> на сообщение кента или напиши <code>/дуэль @username</code>!",
            parse_mode="HTML",
        )
        return

    target_id, target_name = target
    me = await bot.get_me()
    if target_id == challenger.id:
        await message.reply("⚔️ С самим собой стреляться — это в дурку, а не на дуэль.")
        return
    if target_id == me.id:
        await message.reply("⚔️ С судьёй на дуэль не ходят, тебе пиздец без шансов.")
        return

    ch_profile = await db.get_user_profile(chat_id, challenger.id)
    stake = DUEL_STAKE
    for tok in (message.text or "").split()[1:]:
        if tok.isdigit():
            stake = max(5, min(500, int(tok)))
            break

    if not ch_profile or ch_profile.points < stake:
        have = ch_profile.points if ch_profile else 0
        await message.reply(f"💸 Нищеброд! Для дуэли нужно {stake} б., у тебя {have}.")
        return

    _DUEL_SEQ += 1
    duel_id = _DUEL_SEQ
    duel = PendingDuel(
        duel_id=duel_id,
        chat_id=chat_id,
        challenger_id=challenger.id,
        challenger_name=ch_name,
        target_id=target_id,
        target_name=target_name,
        stake=stake,
    )
    _PENDING_DUELS[duel_id] = duel

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"⚔️ Принять ({stake} б.)",
                    callback_data=f"duel:accept:{duel_id}",
                ),
                InlineKeyboardButton(
                    text="🐔 Зассать",
                    callback_data=f"duel:decline:{duel_id}",
                ),
            ]
        ]
    )
    sent = await message.reply(
        f"🔫 <b>ВЫЗОВ НА ДУЭЛЬ!</b>\n"
        f"{html.escape(ch_name)} вызывает {html.escape(target_name)}!\n"
        f"💰 <b>Ставка:</b> {stake} б. | 💀 <b>Бонус проигравшему:</b> клоун на 3 мин.",
        parse_mode="HTML",
        reply_markup=kb,
    )
    duel.message_id = sent.message_id
    asyncio.create_task(_expire_duel(bot, duel_id))


@router.callback_query(F.data.startswith("duel:"))
async def cb_duel(
    callback: CallbackQuery, db: Database, brain: TribunalBrain
) -> None:
    if not callback.data or not callback.from_user:
        return
    parts = callback.data.split(":")
    if len(parts) != 3:
        return
    action, duel_id = parts[1], int(parts[2])
    duel = _PENDING_DUELS.get(duel_id)
    if not duel:
        await callback.answer("Эта дуэль уже закончилась!", show_alert=True)
        return

    if callback.from_user.id != duel.target_id:
        await callback.answer("Не тебя вызывали, сиди смотри!", show_alert=True)
        return

    if action == "decline":
        _PENDING_DUELS.pop(duel_id, None)
        await callback.answer("Слился!")
        if callback.message:
            await callback.message.edit_text(
                f"🐔 <b>{html.escape(duel.target_name)} официально зассал</b> и убежал от дуэли с {html.escape(duel.challenger_name)}!",
                parse_mode="HTML",
            )
        return

    ch_prof = await db.get_user_profile(duel.chat_id, duel.challenger_id)
    tg_prof = await db.get_user_profile(duel.chat_id, duel.target_id)
    stake = duel.stake
    if not ch_prof or ch_prof.points < stake:
        _PENDING_DUELS.pop(duel_id, None)
        await callback.answer("У вызывавшего кончились бабки!", show_alert=True)
        return
    if not tg_prof or tg_prof.points < stake:
        await callback.answer(
            f"У тебя не хватает {stake} б. для дуэли!", show_alert=True
        )
        return

    _PENDING_DUELS.pop(duel_id, None)
    await callback.answer("Погнали!")

    if random.random() < 0.5:
        w_id, w_name = duel.challenger_id, duel.challenger_name
        l_id, l_name = duel.target_id, duel.target_name
    else:
        w_id, w_name = duel.target_id, duel.target_name
        l_id, l_name = duel.challenger_id, duel.challenger_name

    await db.adjust_points(duel.chat_id, w_id, stake)
    await db.adjust_points(duel.chat_id, l_id, -stake)
    await db.set_curse(duel.chat_id, l_id, "parrot", 3)

    bounty_note = ""
    bounty = await db.claim_bounty(duel.chat_id, l_id, w_id)
    if bounty:
        rew = int(bounty["reward"])
        await db.adjust_points(duel.chat_id, w_id, rew)
        bounty_note = f"\n🎯 <b>ЗАКАЗ ВЫПОЛНЕН!</b> За голову {html.escape(l_name)} начислено ещё <b>+{rew} б.</b>!"

    context = await db.get_user_context(duel.chat_id, duel.challenger_id, duel.target_id, limit=15)
    story = await brain.generate_duel_story(w_name, l_name, context)

    if callback.message:
        await callback.message.edit_text(
            f"🔫 <b>ИТОГИ ДУЭЛИ</b>\n\n"
            f"{html.escape(story)}\n\n"
            f"🏆 <b>Победитель:</b> {html.escape(w_name)} (+{stake} б.)\n"
            f"🦜 <b>Проигравший:</b> {html.escape(l_name)} (-{stake} б. и режим клоуна на 3 мин.){bounty_note}",
            parse_mode="HTML",
        )


@router.message(Command("ограбить", "rob"))
async def cmd_rob(message: Message, bot: Bot, db: Database) -> None:
    if not message.from_user:
        return
    chat_id = message.chat.id
    robber = message.from_user
    robber_name = _display_name(robber.username, robber.full_name)
    await db.upsert_user(chat_id, robber.id, robber.username or "", robber.full_name)

    target = await _resolve_target(message, bot, db)
    if not target:
        await message.reply(
            "🥷 Реплайни <code>/ограбить</code> на кента или напиши <code>/ограбить @username</code>!",
            parse_mode="HTML",
        )
        return

    target_id, target_name = target
    me = await bot.get_me()
    if target_id == robber.id:
        await message.reply("🥷 Сам у себя воровать собрался? Ебать ты гений.")
        return
    if target_id == me.id:
        await message.reply("🚨 Попытка ограбить судью! Руки за голову, чепушила.")
        return

    now = time.monotonic()
    key = (chat_id, robber.id)
    last = _ROB_LAST.get(key, 0.0)
    if now - last < ROB_COOLDOWN_SEC:
        left = int(ROB_COOLDOWN_SEC - (now - last))
        await message.reply(f"🚓 Мусора ещё рядом! Жди {left} сек. до следующего налёта.")
        return

    target_key = (chat_id, target_id)
    target_last = _ROB_TARGET_LAST.get(target_key, 0.0)
    if now - target_last < ROB_TARGET_COOLDOWN_SEC:
        left_min = max(1, int((ROB_TARGET_COOLDOWN_SEC - (now - target_last) + 59) // 60))
        await message.reply(
            f"🛡 {html.escape(target_name)} уже под охраной после недавнего налёта — приходи через ~{left_min} мин.!",
            parse_mode="HTML",
        )
        return

    target_prof = await db.get_user_profile(chat_id, target_id)
    if not target_prof or target_prof.points < 10:
        await message.reply(f"💀 У {html.escape(target_name)} даже 10 баллов нет — красть нечего!", parse_mode="HTML")
        return

    _ROB_LAST[key] = now
    _ROB_TARGET_LAST[target_key] = now
    if await db.consume_perk(chat_id, target_id, "rob_trap"):
        robber_prof = await db.get_user_profile(chat_id, robber.id)
        penalty = min(robber_prof.points if robber_prof else 0, 25)
        if penalty > 0:
            await db.adjust_points(chat_id, robber.id, -penalty, reason="Капкан при ограблении")
            await db.adjust_points(chat_id, target_id, penalty, reason="Капкан: штраф вора")
        await message.reply(
            f"🪤 <b>КАПКАН СРАБОТАЛ!</b> {html.escape(robber_name)} полез в карман к {html.escape(target_name)} "
            f"и влетел на <b>-{penalty} б.</b> в пользу жертвы!",
            parse_mode="HTML",
        )
        return
    if await db.consume_reverse_card(chat_id, target_id):
        robber_prof = await db.get_user_profile(chat_id, robber.id)
        backfire = min(robber_prof.points if robber_prof else 0, random.randint(15, 25))
        if backfire > 0:
            await db.adjust_points(chat_id, robber.id, -backfire, reason="Реверс при ограблении")
            await db.adjust_points(chat_id, target_id, backfire, reason="Реверс: откуп вора")
        await message.reply(
            f"🃏 <b>UNO REVERSE!</b> {html.escape(target_name)} выложил Карту Реверса — "
            f"{html.escape(robber_name)} сам обосрался на налёте и отдал жертве <b>{backfire} б.</b>!",
            parse_mode="HTML",
        )
        return

    if random.random() < 0.45:
        stolen = min(target_prof.points, random.randint(15, 25))
        await db.adjust_points(chat_id, target_id, -stolen, reason=f"Ограбил {robber_name}")
        await db.adjust_points(chat_id, robber.id, stolen, reason=f"Ограбление {target_name}")
        bounty_note = ""
        bounty = await db.claim_bounty(chat_id, target_id, robber.id)
        if bounty:
            rew = int(bounty["reward"])
            await db.adjust_points(chat_id, robber.id, rew)
            bounty_note = f"\n🎯 <b>ЗАКАЗ ВЫПОЛНЕН!</b> За голову {html.escape(target_name)} сверху начислено <b>+{rew} б.</b>!"
        await message.reply(
            f"🥷 <b>УСПЕШНОЕ ОГРАБЛЕНИЕ!</b>\n"
            f"{html.escape(robber_name)} в крысу обнёс {html.escape(target_name)} и унёс <b>{stolen} б.</b>!{bounty_note}",
            parse_mode="HTML",
        )
    else:
        robber_prof = await db.get_user_profile(chat_id, robber.id)
        fine = min(robber_prof.points if robber_prof else 0, 15)
        if fine > 0:
            await db.adjust_points(chat_id, robber.id, -fine)
            await db.adjust_points(chat_id, target_id, fine)
        await message.reply(
            f"🚨 <b>НАЛЁТ ПРОВАЛИЛСЯ!</b>\n"
            f"{html.escape(robber_name)} спалился с поличным при попытке обнести {html.escape(target_name)} "
            f"и отдал ему <b>{fine} б.</b> за моральный ущерб!",
            parse_mode="HTML",
        )


@router.message(Command("обещание", "promise"))
async def cmd_promise(message: Message, db: Database) -> None:
    if not message.reply_to_message or not message.reply_to_message.from_user:
        await message.reply(
            "📜 Реплайни <code>/обещание</code> на чью-то громкую клятву, чтобы записать в архив пиздежа!",
            parse_mode="HTML",
        )
        return

    target = message.reply_to_message
    author = target.from_user
    text = (target.text or target.caption or "").strip()
    if not text:
        await message.reply("Там текста нет — нечего фиксировать.")
        return

    name = _display_name(author.username, author.full_name)
    await db.upsert_user(message.chat.id, author.id, author.username or "", author.full_name)
    await db.add_promise(message.chat.id, author.id, name, text)
    await message.reply(
        f"📜 <b>ЗАФИКСИРОВАНО!</b>\n"
        f"{html.escape(name)} поклялся: <i>«{html.escape(text[:180])}»</i>.\n"
        f"Потом посмотрим в <code>/обещания</code>, как он проебётся!",
        parse_mode="HTML",
        reply_to_message_id=target.message_id,
    )


@router.message(Command("обещания", "promises"))
async def cmd_promises_list(message: Message, db: Database) -> None:
    items = await db.get_promises(message.chat.id, limit=10)
    if not items:
        await message.reply("📜 Книга клятв пока пуста — никто ещё не успел попиздеть впустую.")
        return

    lines = ["📜 <b>КНИГА ОБЕЩАНИЙ ЧАТА (последние 10):</b>\n"]
    for i, item in enumerate(items, 1):
        dt = datetime.datetime.fromtimestamp(float(item["created_at"])).strftime("%d.%m")
        lines.append(
            f"{i}. <b>{html.escape(str(item['username']))}</b> ({dt}): "
            f"<i>«{html.escape(str(item['text'])[:110])}»</i>"
        )
    await message.reply("\n".join(lines), parse_mode="HTML")


@router.message(Command("гороскоп", "horoscope"))
async def cmd_horoscope(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    chat_id = message.chat.id
    target = await _resolve_target(message, bot, db)
    if target:
        target_id, name = target
    elif message.from_user:
        target_id = message.from_user.id
        name = _display_name(message.from_user.username, message.from_user.full_name)
        await db.upsert_user(
            chat_id, target_id, message.from_user.username or "", message.from_user.full_name
        )
    else:
        return

    quotes = await db.get_user_message_archive(chat_id, target_id, limit=15)
    context = await db.get_user_context(chat_id, target_id, limit=15)
    horoscope = await brain.generate_horoscope(name, quotes, context)

    await message.reply(
        f"🔮 <b>ГОРОСКОП НА СЕГОДНЯ // {html.escape(name)}</b>\n\n{html.escape(horoscope)}",
        parse_mode="HTML",
    )


@router.message(Command("пародия", "parody", "клон"))
async def cmd_parody(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    chat_id = message.chat.id
    target = await _resolve_target(message, bot, db)
    if target:
        target_id, name = target
    else:
        me = await bot.get_me()
        pair = await db.get_two_random_users(chat_id, exclude_ids=(me.id,))
        if not pair:
            await message.reply("🎭 В базе пока никого нет для пародии!")
            return
        target_id, name = pair[0]

    quotes = await db.get_user_message_archive(chat_id, target_id, limit=30)
    context = await db.get_user_context(chat_id, target_id, limit=15)
    parody = await brain.generate_parody(name, quotes, context)

    await message.reply(
        f"🎭 <b>{html.escape(name)} (нейроклон):</b>\n<i>«{html.escape(parody)}»</i>",
        parse_mode="HTML",
    )


@router.message(Command("отмазка", "excuse", "адвокат"))
async def cmd_excuse(
    message: Message, db: Database, brain: TribunalBrain
) -> None:
    if not message.from_user:
        return
    chat_id = message.chat.id
    args_text = (message.text or "").split(maxsplit=1)
    extra = args_text[1].strip() if len(args_text) > 1 else ""

    if message.reply_to_message and message.reply_to_message.from_user:
        target = message.reply_to_message.from_user
        target_uid = target.id
        name = _display_name(target.username, target.full_name)
        situation = (
            message.reply_to_message.text or message.reply_to_message.caption or extra or "очередной косяк"
        ).strip()
        reply_id = message.reply_to_message.message_id
    else:
        target_uid = message.from_user.id
        name = _display_name(message.from_user.username, message.from_user.full_name)
        situation = extra or "проспал и никуда не пошёл"
        reply_id = message.message_id

    context = await db.get_user_context(chat_id, target_uid, limit=12)
    excuse = await brain.generate_excuse(name, situation, context)
    await message.reply(
        f"💼 <b>АДВОКАТ ЧАТА // ОТМАЗКА ДЛЯ {html.escape(name)}:</b>\n\n{html.escape(excuse)}",
        parse_mode="HTML",
        reply_to_message_id=reply_id,
    )


@router.message(Command("рулетка", "roulette", "казино"))
async def cmd_roulette(message: Message, db: Database) -> None:
    if not message.from_user:
        return
    chat_id = message.chat.id
    user = message.from_user
    name = _display_name(user.username, user.full_name)
    await db.upsert_user(chat_id, user.id, user.username or "", user.full_name)

    parts = (message.text or "").split()
    stake = 20
    if len(parts) > 1:
        try:
            raw_stake = int(parts[1])
        except ValueError:
            await message.reply("🎰 Укажи ставку числом, например: <code>/рулетка 20</code>", parse_mode="HTML")
            return
        if raw_stake < 5 or raw_stake > 500:
            await message.reply("🎰 Ставка должна быть от 5 до 500 б.!")
            return
        stake = raw_stake

    prof = await db.get_user_profile(chat_id, user.id)
    have = prof.points if prof else 0
    if have < stake:
        await message.reply(f"🎰 Нищеброд! У тебя {have} б., а ставишь {stake} б.")
        return

    override_cd = await db.get_command_cooldown(chat_id, "рулетка")
    cooldown_sec = ROULETTE_COOLDOWN_SEC if override_cd is None else override_cd
    if cooldown_sec > 0:
        now = time.monotonic()
        key = (chat_id, user.id)
        last = _ROULETTE_LAST.get(key)
        if last is not None and now - last < cooldown_sec:
            left_sec = int(cooldown_sec - (now - last))
            await message.reply(
                f"🎰 Рулетка остывает! Следующая крутка через {format_cooldown(left_sec)}."
            )
            return
        _ROULETTE_LAST[key] = now

    roll = random.random()
    if roll < 0.04:
        win = stake * 3
        bal = await db.adjust_points(chat_id, user.id, win, reason="Рулетка: джекпот ×4")
        await message.reply(
            f"🤑 <b>ДЖЕКПОТ ×4!!</b> {html.escape(name)} сорвал куш: <b>+{win} б.</b> (баланс: {bal} б.)!",
            parse_mode="HTML",
        )
    elif roll < 0.44:
        bal = await db.adjust_points(chat_id, user.id, stake, reason="Рулетка: победа ×2")
        await message.reply(
            f"🎰 <b>ЗАНОС ×2!</b> {html.escape(name)} выиграл <b>+{stake} б.</b> (баланс: {bal} б.).",
            parse_mode="HTML",
        )
    else:
        bal = await db.adjust_points(chat_id, user.id, -stake, reason="Рулетка: проигрыш")
        await db.adjust_treasury(chat_id, stake)
        await message.reply(
            f"💸 <b>ПРОЁБАНО!</b> {html.escape(name)} спустил <b>{stake} б.</b> в казино (всё ушло в /общак, баланс: {bal} б.)!",
            parse_mode="HTML",
        )


def _parse_duration_sec(raw: str) -> Optional[int]:
    """Parse duration like '30м', '10m', '45с', '1ч', '300', '0', or 'сброс' (-1)."""
    s = raw.strip().lower()
    if s in ("сброс", "reset", "default", "дефолт"):
        return -1
    if s in ("off", "выкл", "нет"):
        return 0
    if s.isdigit():
        return min(86400, int(s))

    for suffix, mult in (
        ("сек", 1), ("с", 1), ("sec", 1), ("s", 1),
        ("мин", 60), ("м", 60), ("min", 60), ("m", 60),
        ("час", 3600), ("ч", 3600), ("hr", 3600), ("h", 3600),
    ):
        if s.endswith(suffix):
            num = s[: -len(suffix)].strip()
            if num.isdigit():
                return min(86400, int(num) * mult)
    return None


_DEFAULT_TIMEOUT_HINTS: dict[str, str] = {
    "рулетка": "30 мин. (по умолчанию)",
    "ограбить": "5 мин. (игрок) / 15 мин. (цель)",
    "рейд": "5 мин. (на чат)",
    "налог": "5 мин. (на чат)",
    "штраф": "5 мин. (на цель)",
    "взлом": "3 мин.",
    "репорт": "1 мин.",
}


@router.message(Command("таймаут", "timeout", "кд", "cooldown"))
async def cmd_timeout(message: Message, bot: Bot, db: Database) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    parts = (message.text or "").split()[1:]

    if not parts:
        all_cds = await db.get_all_command_cooldowns(chat_id)
        lines = ["⏱ <b>Таймауты команд в этом чате:</b>"]
        if all_cds:
            lines.append("\n<b>Настроенные админами:</b>")
            for c, sec in all_cds.items():
                val = "отключён" if sec == 0 else format_cooldown(sec)
                lines.append(f"• <code>/{html.escape(c)}</code> — <b>{val}</b>")
        else:
            lines.append("• <i>Индивидуальных настроек от админов пока нет.</i>")

        lines.append("\n<b>Текущие встроенные таймауты:</b>")
        for cmd_name, desc in _DEFAULT_TIMEOUT_HINTS.items():
            if cmd_name == "рулетка" and "рулетка" in all_cds:
                ov = all_cds["рулетка"]
                val = "отключён" if ov == 0 else format_cooldown(ov)
                lines.append(f"• <code>/рулетка</code> — <b>{val}</b> <i>(переопределён)</i>")
            else:
                lines.append(f"• <code>/{cmd_name}</code> — {desc}")
        lines.append("• <i>Общий антиспам: тяжёлые команды — 10 сек., лёгкие — 3 сек., чат-команды — 15 сек.</i>")

        lines.append(
            "\n<b>Как настроить:</b>\n"
            "• <code>/таймаут рулетка 30м</code> — 30 минут\n"
            "• <code>/таймаут анекдот 60с</code> — 60 секунд\n"
            "• <code>/таймаут дуэль 2ч</code> — 2 часа\n"
            "• <code>/таймаут рулетка 0</code> — убрать таймаут\n"
            "• <code>/таймаут рулетка сброс</code> — вернуть по умолчанию"
        )
        await message.reply("\n".join(lines), parse_mode="HTML")
        return

    raw_cmd = parts[0].strip().lstrip("/").split("@")[0].lower()
    if not raw_cmd:
        await message.reply("⏱ Укажи команду, например: <code>/таймаут рулетка 30м</code>", parse_mode="HTML")
        return
    canonical = normalize_command_name(raw_cmd)

    if len(parts) == 1:
        cur = await db.get_command_cooldown(chat_id, canonical)
        if cur is None:
            default_note = _DEFAULT_TIMEOUT_HINTS.get(canonical, "стандартный (антиспам 3–15 сек.)")
            await message.reply(
                f"⏱ Для <code>/{html.escape(canonical)}</code> отдельный таймаут не задан — {default_note}.",
                parse_mode="HTML",
            )
        elif cur == 0:
            await message.reply(
                f"⏱ Для <code>/{html.escape(canonical)}</code> таймаут <b>отключён</b>.",
                parse_mode="HTML",
            )
        else:
            await message.reply(
                f"⏱ Таймаут для <code>/{html.escape(canonical)}</code>: <b>{format_cooldown(cur)}</b>.",
                parse_mode="HTML",
            )
        return

    dur = _parse_duration_sec(parts[1])
    if dur is None:
        await message.reply(
            "❌ Не понял время. Примеры: <code>30м</code>, <code>60с</code>, <code>1ч</code>, <code>300</code>, <code>0</code>, <code>сброс</code>.",
            parse_mode="HTML",
        )
        return

    if dur < 0:
        await db.delete_command_cooldown(chat_id, canonical)
        if canonical == "рулетка":
            for k in [k for k in _ROULETTE_LAST if k[0] == chat_id]:
                _ROULETTE_LAST.pop(k, None)
        default_note = " (вернулся стандартный 30 мин.)" if canonical == "рулетка" else ""
        await message.reply(
            f"♻️ Таймаут для <code>/{html.escape(canonical)}</code> сброшен{default_note}.",
            parse_mode="HTML",
        )
        return

    await db.set_command_cooldown(chat_id, canonical, dur)
    if canonical == "рулетка" and dur == 0:
        for k in [k for k in _ROULETTE_LAST if k[0] == chat_id]:
            _ROULETTE_LAST.pop(k, None)
    if dur == 0:
        await message.reply(
            f"🔓 Таймаут для <code>/{html.escape(canonical)}</code> <b>отключён</b>.",
            parse_mode="HTML",
        )
    else:
        await message.reply(
            f"⏱ Таймаут для <code>/{html.escape(canonical)}</code> установлен: <b>{format_cooldown(dur)}</b> (макс. 24 ч.).",
            parse_mode="HTML",
        )


def _kindness_label(k: int) -> str:
    if k <= 0:
        return "😈 Классический токсичный трибунал"
    if k < 30:
        return "😏 Чуть мягче, с лёгкой иронией"
    if k < 60:
        return "🙂 Дружелюбный и добродушный приятель"
    if k < 90:
        return "🥰 Очень добрый, без мата и токсичности"
    return "🕊 Максимальная доброта и поддержка"


@router.message(Command("доброта", "kindness"))
async def cmd_kindness(message: Message, bot: Bot, db: Database) -> None:
    if not await _require_admin(message, bot):
        return
    if not message.from_user:
        return
    chat_id = message.chat.id
    user = message.from_user
    await db.upsert_user(chat_id, user.id, user.username or "", user.full_name)
    parts = (message.text or "").split()[1:]

    def _parse_val(token: str) -> Optional[int]:
        s = token.strip().lower()
        if s in ("сброс", "reset", "default", "дефолт"):
            return -1
        s = s.rstrip("%")
        if s.lstrip("-").isdigit():
            return max(0, min(100, int(s)))
        return None

    # Reply to another user without mention: /доброта [значение]
    reply_target: Optional[tuple[int, str]] = None
    if (
        message.reply_to_message
        and message.reply_to_message.from_user
        and message.reply_to_message.from_user.id != user.id
    ):
        ru = message.reply_to_message.from_user
        await db.upsert_user(chat_id, ru.id, ru.username or "", ru.full_name)
        reply_target = (ru.id, _display_name(ru.username, ru.full_name))

    if not parts:
        if reply_target is not None:
            tid, tname = reply_target
            personal = await db.get_user_kindness(chat_id, tid)
            eff = await db.get_effective_kindness(chat_id, tid)
            src = "личная настройка" if personal is not None else "общий уровень чата"
            await message.reply(
                f"💖 <b>Доброта для {html.escape(tname)}:</b> <b>{eff}/100</b> ({src})\n"
                f"Режим: {_kindness_label(eff)}",
                parse_mode="HTML",
            )
            return

        personal = await db.get_user_kindness(chat_id, user.id)
        chat_def = await db.get_kindness(chat_id)
        eff = personal if personal is not None else chat_def
        src = "личная настройка" if personal is not None else f"общий уровень чата ({chat_def}/100)"
        await message.reply(
            f"💖 <b>Твоя доброта бота:</b> <b>{eff}/100</b> ({src})\n"
            f"Режим: {_kindness_label(eff)}\n\n"
            "<b>Управление (только для админов):</b>\n"
            "• <code>/доброта @ник 80</code> (или реплаем <code>/доброта 80</code>) — доброта для юзера\n"
            "• <code>/доброта @ник сброс</code> — вернуть юзера к общему уровню чата\n"
            "• <code>/доброта 80</code> — доброта лично для тебя\n"
            "• <code>/доброта чат 50</code> — общий уровень чата (<code>0..100</code>)",
            parse_mode="HTML",
        )
        return

    first = parts[0].strip().lower()
    # Chat-wide default: /доброта чат <0-100>
    if first in ("чат", "всем", "chat", "default", "all"):
        if not await _require_admin(message, bot):
            return
        if len(parts) < 2:
            chat_def = await db.get_kindness(chat_id)
            await message.reply(
                f"💖 <b>Общая доброта чата по умолчанию:</b> <b>{chat_def}/100</b>\n"
                f"Режим: {_kindness_label(chat_def)}",
                parse_mode="HTML",
            )
            return
        parsed = _parse_val(parts[1])
        if parsed is None:
            await message.reply(
                "💖 Укажи число от <code>0</code> до <code>100</code>, например: <code>/доброта чат 50</code>",
                parse_mode="HTML",
            )
            return
        val = await db.set_kindness(chat_id, 0 if parsed < 0 else parsed)
        await message.reply(
            f"💖 <b>Общая доброта чата обновлена:</b> <b>{val}/100</b>\n"
            f"Режим: {_kindness_label(val)}",
            parse_mode="HTML",
        )
        return

    # Target user via @mention: /доброта @user [значение]
    if parts[0].startswith("@"):
        found = await db.get_user_by_username(chat_id, parts[0])
        if not found:
            await message.reply(f"🤷‍♂️ Не нашёл в чате пользователя {html.escape(parts[0])}.")
            return
        tid, tname = found
        if len(parts) < 2:
            personal = await db.get_user_kindness(chat_id, tid)
            eff = await db.get_effective_kindness(chat_id, tid)
            src = "личная настройка" if personal is not None else "общий уровень чата"
            await message.reply(
                f"💖 <b>Доброта для {html.escape(tname)}:</b> <b>{eff}/100</b> ({src})\n"
                f"Режим: {_kindness_label(eff)}",
                parse_mode="HTML",
            )
            return
        if tid != user.id and not await _require_admin(message, bot):
            return
        parsed = _parse_val(parts[1])
        if parsed is None:
            await message.reply(
                "💖 Укажи число от <code>0</code> до <code>100</code> или <code>сброс</code>.",
                parse_mode="HTML",
            )
            return
        if parsed < 0:
            await db.set_user_kindness(chat_id, tid, None)
            eff = await db.get_effective_kindness(chat_id, tid)
            await message.reply(
                f"♻️ Личная доброта для {html.escape(tname)} сброшена (теперь общий уровень чата: <b>{eff}/100</b>).",
                parse_mode="HTML",
            )
        else:
            val = await db.set_user_kindness(chat_id, tid, parsed)
            assert val is not None
            await message.reply(
                f"💖 <b>Доброта для {html.escape(tname)}:</b> <b>{val}/100</b>\n"
                f"Режим: {_kindness_label(val)}",
                parse_mode="HTML",
            )
        return

    # Single value: either for reply_target (admin) or for self (any user)
    parsed = _parse_val(parts[0])
    if parsed is None:
        await message.reply(
            "💖 Укажи число от <code>0</code> до <code>100</code> (или <code>сброс</code>), например: <code>/доброта 75</code>",
            parse_mode="HTML",
        )
        return

    if reply_target is not None:
        if not await _require_admin(message, bot):
            return
        tid, tname = reply_target
        if parsed < 0:
            await db.set_user_kindness(chat_id, tid, None)
            eff = await db.get_effective_kindness(chat_id, tid)
            await message.reply(
                f"♻️ Личная доброта для {html.escape(tname)} сброшена (теперь <b>{eff}/100</b>).",
                parse_mode="HTML",
            )
        else:
            val = await db.set_user_kindness(chat_id, tid, parsed)
            assert val is not None
            await message.reply(
                f"💖 <b>Доброта для {html.escape(tname)}:</b> <b>{val}/100</b>\n"
                f"Режим: {_kindness_label(val)}",
                parse_mode="HTML",
            )
        return

    if parsed < 0:
        await db.set_user_kindness(chat_id, user.id, None)
        eff = await db.get_effective_kindness(chat_id, user.id)
        await message.reply(
            f"♻️ Твоя личная настройка доброты сброшена — теперь как в чате (<b>{eff}/100</b>).",
            parse_mode="HTML",
        )
    else:
        val = await db.set_user_kindness(chat_id, user.id, parsed)
        assert val is not None
        await message.reply(
            f"💖 <b>Твоя доброта бота обновлена:</b> <b>{val}/100</b>\n"
            f"Режим: {_kindness_label(val)}",
            parse_mode="HTML",
        )


@router.message(Command("исповедь", "confess"))
async def cmd_confess(message: Message, bot: Bot, db: Database) -> None:
    if not message.from_user:
        return
    if message.chat.type != "private":
        try:
            await message.delete()
        except Exception:
            pass
        await message.answer(
            "🕯 Пиши <code>/исповедь текст</code> мне в личку, а не в общий чат — иначе все увидят, кто это высрал!",
            parse_mode="HTML",
        )
        return

    parts = (message.text or "").split(maxsplit=1)
    confession = parts[1].strip() if len(parts) > 1 else ""
    if not confession:
        await message.reply(
            "🕯 Напиши так: <code>/исповедь я вчера съел чужую шаурму из холодильника</code>",
            parse_mode="HTML",
        )
        return

    chats = await db.get_user_group_chats(message.from_user.id)
    if not chats:
        await message.reply("🤷‍♂️ Я не вижу ни одного общего группового чата, где ты уже писал сообщения.")
        return

    sent_count = 0
    for gid in chats[:3]:
        try:
            await bot.send_message(
                gid,
                f"🕯 <b>АНОНИМНАЯ ИСПОВЕДЬ ИЗ ЧАТА:</b>\n\n<i>«{html.escape(confession[:500])}»</i>",
                parse_mode="HTML",
            )
            sent_count += 1
        except Exception:
            pass

    if sent_count:
        await message.reply("🕯 Вброшено анонимно в чат! Пусть теперь гадают, кто это.")
    else:
        await message.reply("❌ Не получилось отправить в чат — проверь, что бот там ещё есть.")


@router.message(Command("передать", "перевести", "pay", "give"))
async def cmd_transfer(message: Message, bot: Bot, db: Database) -> None:
    if not message.from_user:
        return
    chat_id = message.chat.id
    sender = message.from_user
    sender_name = _display_name(sender.username, sender.full_name)
    await db.upsert_user(chat_id, sender.id, sender.username or "", sender.full_name)

    parts = (message.text or "").split()[1:]
    amount: Optional[int] = None
    for p in parts:
        if p.isdigit():
            amount = int(p)
            break

    target = await _resolve_target(message, bot, db)
    if not target or amount is None or amount <= 0:
        await message.reply(
            "💸 Используй так: <code>/передать @user 50</code> или реплаем <code>/передать 50</code>",
            parse_mode="HTML",
        )
        return

    target_id, target_name = target
    me = await bot.get_me()
    if target_id == sender.id or target_id == me.id:
        await message.reply("💸 Самому себе или судье переводить нельзя!")
        return

    now = time.monotonic()
    tr_key = (chat_id, sender.id)
    if now - _TRANSFER_LAST.get(tr_key, 0.0) < 60.0:
        left = int(60.0 - (now - _TRANSFER_LAST[tr_key]))
        await message.reply(f"💸 Подожди {left} сек. перед следующим переводом.")
        return

    prof = await db.get_user_profile(chat_id, sender.id)
    have = prof.points if prof else 0
    if have < amount:
        await message.reply(f"💸 У тебя всего {have} б., не хватает на перевод {amount} б.")
        return

    _TRANSFER_LAST[tr_key] = now
    is_vip = await db.get_perk_remaining(chat_id, sender.id, "vip_status") > 0
    fee = 0 if (is_vip or amount < 20) else max(1, amount // 20)
    received = amount - fee
    s_bal = await db.adjust_points(chat_id, sender.id, -amount, reason=f"Перевод → {target_name}")
    t_bal = await db.adjust_points(chat_id, target_id, received, reason=f"Перевод ← {sender_name}")
    if fee > 0:
        await db.adjust_treasury(chat_id, fee)
    fee_note = f" (комиссия {fee} б. → /общак)" if fee > 0 else (" (👑 VIP 0%)" if is_vip else "")
    await message.reply(
        f"💸 <b>ПЕРЕВОД ВЫПОЛНЕН</b>\n"
        f"{html.escape(sender_name)} скинул <b>{received} б.</b> → {html.escape(target_name)}{fee_note}\n"
        f"<i>Баланс: {s_bal} б. / {t_bal} б.</i>",
        parse_mode="HTML",
    )


@router.message(Command("психотип", "psyche", "портрет"))
async def cmd_psychotype(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    chat_id = message.chat.id
    target = await _resolve_target(message, bot, db)
    if target:
        target_id, name = target
    elif message.from_user:
        target_id = message.from_user.id
        name = _display_name(message.from_user.username, message.from_user.full_name)
        await db.upsert_user(
            chat_id, target_id, message.from_user.username or "", message.from_user.full_name
        )
    else:
        return

    quotes = await db.get_user_message_archive(chat_id, target_id, limit=35)
    context = await db.get_user_context(chat_id, target_id, limit=15)
    profile_text = await brain.analyze_psychotype(name, quotes, context)

    await message.reply(
        f"🧠 <b>ПСИХОТИП // {html.escape(name)}</b>\n\n{html.escape(profile_text)}",
        parse_mode="HTML",
    )


@router.message(Command("оракул", "oracle", "шар"))
async def cmd_oracle(
    message: Message, db: Database, brain: TribunalBrain
) -> None:
    if not message.from_user:
        return
    parts = (message.text or "").split(maxsplit=1)
    question = parts[1].strip() if len(parts) > 1 else ""
    if not question and message.reply_to_message:
        question = (
            message.reply_to_message.text or message.reply_to_message.caption or ""
        ).strip()
    if not question:
        await message.reply(
            "🔮 Задай вопрос, например: <code>/оракул идти завтра на работу?</code>",
            parse_mode="HTML",
        )
        return

    name = _display_name(message.from_user.username, message.from_user.full_name)
    context = await db.get_recent_context(message.chat.id, limit=8)
    answer = await brain.ask_oracle(name, question, context)

    await message.reply(
        f"🔮 <b>ОРАКУЛ ЧАТА ОТВЕЧАЕТ {html.escape(name)}:</b>\n\n{html.escape(answer)}",
        parse_mode="HTML",
    )


def _build_shop_kb(owner_id: int, page: int = 0) -> InlineKeyboardMarkup:
    pages: list[list[list[InlineKeyboardButton]]] = [
        [
            [
                InlineKeyboardButton(
                    text="🕊 Снять прослушку/клоуна (80 б.)",
                    callback_data=f"shop:uncut:{owner_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🛡 Иммунитет от /суд 30м (120 б.)",
                    callback_data=f"shop:immune:{owner_id}",
                ),
                InlineKeyboardButton(
                    text="🪤 Капкан 2ч (100 б.)",
                    callback_data=f"shop:trap:{owner_id}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🃏 Карта Реверса (160 б.)",
                    callback_data=f"shop:reverse:{owner_id}",
                ),
                InlineKeyboardButton(
                    text="🎭 Крыша судьи 2ч (120 б.)",
                    callback_data=f"shop:roof:{owner_id}",
                ),
            ],
        ],
        [
            [
                InlineKeyboardButton(
                    text="⚡ Голос в суде ×3 (100 б.)",
                    callback_data=f"shop:boost3:{owner_id}",
                ),
                InlineKeyboardButton(
                    text="⚖️ Оправдание +3 (150 б.)",
                    callback_data=f"shop:acquit3:{owner_id}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="⚖️ Двойной приговор (160 б.)",
                    callback_data=f"shop:doubleverdict:{owner_id}",
                ),
                InlineKeyboardButton(
                    text="💼 Развал дела (220 б.)",
                    callback_data=f"shop:dismiss:{owner_id}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🧲 Магнит ×2 1ч (130 б.)",
                    callback_data=f"shop:magnet:{owner_id}",
                ),
                InlineKeyboardButton(
                    text="💣 Пороховая бочка (150 б.)",
                    callback_data=f"shop:barrel:{owner_id}",
                ),
            ],
        ],
        [
            [
                InlineKeyboardButton(
                    text="🎰 Налёт на общак (100 б.)",
                    callback_data=f"shop:heist:{owner_id}",
                ),
                InlineKeyboardButton(
                    text="🎁 Подарок с подвохом (90 б.)",
                    callback_data=f"shop:gift:{owner_id}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🎯 Сглаз без суда (180 б.)",
                    callback_data=f"shop:hex:{owner_id}",
                ),
                InlineKeyboardButton(
                    text="🃏 Кража перка (180 б.)",
                    callback_data=f"shop:stealperk:{owner_id}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🧨 Чёрная метка 1ч (180 б.)",
                    callback_data=f"shop:mark:{owner_id}",
                ),
                InlineKeyboardButton(
                    text="🔄 Обнулить ходки (1500 б.)",
                    callback_data=f"shop:clean:{owner_id}",
                ),
            ],
        ],
        [
            [
                InlineKeyboardButton(
                    text="🔰 Премиум-страховка 3д (500 б.)",
                    callback_data=f"shop:shield3d:{owner_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="👑 Статус «Теневой Магнат» 7д (700 б.)",
                    callback_data=f"shop:vip_status:{owner_id}",
                )
            ],
        ],
    ]
    total = len(pages)
    p = page % total
    rows = list(pages[p])
    rows.append(
        [
            InlineKeyboardButton(text="◀️", callback_data=f"shop:page:{owner_id}:{(p - 1) % total}"),
            InlineKeyboardButton(text=f"📄 {p + 1}/{total}", callback_data=f"shop:noop:{owner_id}"),
            InlineKeyboardButton(text="▶️", callback_data=f"shop:page:{owner_id}:{(p + 1) % total}"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(Command("магазин", "shop"))
async def cmd_shop(message: Message, db: Database) -> None:
    if not message.from_user:
        return
    await db.upsert_user(
        message.chat.id,
        message.from_user.id,
        message.from_user.username or "",
        message.from_user.full_name,
    )
    prof = await db.get_user_profile(message.chat.id, message.from_user.id)
    pts = prof.points if prof else 0
    rev_cnt = await db.get_reverse_cards(message.chat.id, message.from_user.id)
    extras = await db.get_user_dossier_extras(message.chat.id, message.from_user.id)
    imm_sec = await db.get_perk_remaining(message.chat.id, message.from_user.id, "court_immune")
    imm_line = (
        f"🛡 Иммунитет от /суд: <b>активен (~{max(1, (imm_sec + 59) // 60)} мин.)</b>"
        if imm_sec > 0
        else "🛡 Иммунитет от /суд: <i>нет</i>"
    )
    active_bits: list[str] = []
    if extras["active_curse"]:
        c_name = "прослушка" if extras["active_curse"] == "wiretap" else "клоун"
        active_bits.append(f"{c_name} (~{extras['curse_left_min']} мин.)")
    if extras["title_left_min"] and prof and prof.title:
        active_bits.append(f"тег «{html.escape(prof.title)}» (~{extras['title_left_min']} мин.)")
    status_line = (
        f"🪄 Сейчас на тебе: <b>{', '.join(active_bits)}</b>"
        if active_bits
        else "✨ Наказаний сейчас нет"
    )

    kb = _build_shop_kb(message.from_user.id, page=0)
    perks = await db.list_active_perks(message.chat.id, message.from_user.id)
    trap_sec = perks.get("rob_trap", 0)
    x3_cnt = perks.get("vote_x3", 0)
    roof_sec = perks.get("judge_roof", 0)
    mag_sec = perks.get("points_magnet", 0)
    dbl_cnt = perks.get("double_verdict", 0)
    mark_sec = perks.get("black_mark", 0)
    vip_sec = perks.get("vip_status", 0)
    perks_line = ""
    if trap_sec > 0 or x3_cnt > 0 or roof_sec > 0 or mag_sec > 0 or dbl_cnt > 0 or mark_sec > 0 or vip_sec > 0:
        bits = []
        if vip_sec > 0:
            bits.append(f"👑 магнат (~{max(1, vip_sec // 3600)}ч)")
        if trap_sec > 0:
            bits.append(f"🪤 капкан (~{max(1, (trap_sec + 59) // 60)}м)")
        if x3_cnt > 0:
            bits.append(f"⚡ голос ×3 ({x3_cnt} шт.)")
        if roof_sec > 0:
            bits.append(f"🎭 крыша (~{max(1, (roof_sec + 59) // 60)}м)")
        if mag_sec > 0:
            bits.append(f"🧲 магнит ×2 (~{max(1, (mag_sec + 59) // 60)}м)")
        if dbl_cnt > 0:
            bits.append(f"⚖️ двойной приговор ({dbl_cnt} шт.)")
        if mark_sec > 0:
            bits.append(f"🧨 чёрная метка (~{max(1, (mark_sec + 59) // 60)}м)")
        perks_line = f"🎒 Перки: <b>{', '.join(bits)}</b>\n"
    await message.reply(
        f"🛒 <b>МАГАЗИН ЧАТА</b>\n"
        f"💰 Твой баланс: <b>{pts} б.</b> | 🃏 Карт реверса: <b>{rev_cnt}/3</b>\n"
        f"{imm_line}\n"
        f"{perks_line}"
        f"{status_line}\n\n"
        f"Выбирай чит:",
        parse_mode="HTML",
        reply_markup=kb,
    )


@router.callback_query(F.data.startswith("shop:"))
async def cb_shop(
    callback: CallbackQuery, bot: Bot, db: Database, settings: Settings
) -> None:
    if not callback.data or not callback.from_user or not callback.message:
        return
    parts = callback.data.split(":")
    if len(parts) not in (3, 4):
        return
    item, owner_id = parts[1], int(parts[2])
    if callback.from_user.id != owner_id:
        await callback.answer("Открой свой /магазин, не тыкай в чужой!", show_alert=True)
        return

    if item == "noop":
        await callback.answer()
        return
    if item == "page" and len(parts) == 4:
        try:
            page = int(parts[3])
        except ValueError:
            page = 0
        try:
            await callback.message.edit_reply_markup(reply_markup=_build_shop_kb(owner_id, page=page))
        except Exception:
            pass
        await callback.answer()
        return

    chat_id = callback.message.chat.id
    user_id = callback.from_user.id
    prof = await db.get_user_profile(chat_id, user_id)
    pts = prof.points if prof else 0
    name = _display_name(callback.from_user.username, callback.from_user.full_name)

    if item == "uncut":
        cost = 80
        curse = await db.get_active_curse(chat_id, user_id)
        has_title, prev_tag = await db.clear_title_and_get_prev(chat_id, user_id)
        if not curse and not has_title:
            await callback.answer("На тебе и так нет прослушки, клоуна или тега!", show_alert=True)
            return
        if pts < cost:
            await callback.answer(f"Не хватает баллов! Нужно {cost} б., у тебя {pts}.", show_alert=True)
            return
        await db.adjust_points(chat_id, user_id, -cost)
        await db.clear_curse(chat_id, user_id)
        if callback.message.chat.type in ("group", "supergroup") and (has_title or prev_tag is not None):
            await restore_chat_tag(bot, chat_id, user_id, prev_tag)
        await callback.answer("Свобода куплена!")
        await callback.message.edit_text(
            f"🕊 {html.escape(name)} откупился за <b>{cost} б.</b> — прослушка, клоун и позорный тег сняты!",
            parse_mode="HTML",
        )
    elif item == "immune":
        cost = 120
        if pts < cost:
            await callback.answer(f"Не хватает баллов! Нужно {cost} б., у тебя {pts}.", show_alert=True)
            return
        await db.adjust_points(chat_id, user_id, -cost)
        await db.grant_perk(chat_id, user_id, "court_immune", minutes=30)
        await callback.answer("Иммунитет активирован на 30 минут!")
        await callback.message.edit_text(
            f"🛡 {html.escape(name)} купил <b>неприкосновенность от /суд на 30 мин.</b> за {cost} б.!",
            parse_mode="HTML",
        )
    elif item == "reverse":
        cost = 160
        rev_cnt = await db.get_reverse_cards(chat_id, user_id)
        if rev_cnt >= 3:
            await callback.answer("Максимум 3 Карты Реверса на руках!", show_alert=True)
            return
        if pts < cost:
            await callback.answer(f"Не хватает баллов! Нужно {cost} б., у тебя {pts}.", show_alert=True)
            return
        await db.adjust_points(chat_id, user_id, -cost)
        await db.adjust_treasury(chat_id, cost // 2)
        new_rev = await db.add_reverse_card(chat_id, user_id, 1)
        await callback.answer(f"🃏 Карта Реверса куплена! На руках: {new_rev}/3")
        await callback.message.edit_text(
            f"🃏 {html.escape(name)} прикупил <b>Карту Реверса</b> за {cost} б. (в запасе: {new_rev}/3)!\n"
            f"<i>Развернёт следующий /суд, /штраф или /ограбить обратно на нападающего.</i>",
            parse_mode="HTML",
        )
    elif item == "trap":
        cost = 100
        if pts < cost:
            await callback.answer(f"Не хватает баллов! Нужно {cost} б., у тебя {pts}.", show_alert=True)
            return
        await db.adjust_points(chat_id, user_id, -cost)
        await db.grant_perk(chat_id, user_id, "rob_trap", minutes=120)
        await callback.answer("🪤 Капкан поставлен на 2 часа!")
        await callback.message.edit_text(
            f"🪤 {html.escape(name)} поставил <b>капкан от воров на 2 часа</b> за {cost} б.!\n"
            f"<i>Следующий /ограбить или /взлом по нему влетит на -25 б. в пользу жертвы.</i>",
            parse_mode="HTML",
        )
    elif item == "boost3":
        cost = 100
        if pts < cost:
            await callback.answer(f"Не хватает баллов! Нужно {cost} б., у тебя {pts}.", show_alert=True)
            return
        await db.adjust_points(chat_id, user_id, -cost)
        cnt = await db.grant_perk(chat_id, user_id, "vote_x3", charges=1)
        await callback.answer(f"⚡ Усилитель ×3 куплен! В запасе: {cnt}")
        await callback.message.edit_text(
            f"⚡ {html.escape(name)} купил <b>усилитель голоса ×3</b> за {cost} б. (в запасе: {cnt})!\n"
            f"<i>Следующий твой голос присяжного на /суд пойдёт сразу за 3 голоса.</i>",
            parse_mode="HTML",
        )
    elif item == "heist":
        cost = 100
        treasury = await db.get_treasury(chat_id)
        if treasury < 60:
            await callback.answer(f"В общаке всего {treasury} б. (минимум 60 б. для налёта)!", show_alert=True)
            return
        if pts < cost:
            await callback.answer(f"Не хватает баллов! Нужно {cost} б., у тебя {pts}.", show_alert=True)
            return
        await db.adjust_points(chat_id, user_id, -cost)
        if random.random() < 0.35:
            loot = min(treasury, max(50, treasury // 3))
            await db.adjust_treasury(chat_id, -loot)
            bal = await db.adjust_points(chat_id, user_id, loot)
            await callback.answer(f"💰 Куш! +{loot} б.!")
            await callback.message.edit_text(
                f"🎰 <b>НАЛЁТ УДАЛСЯ!</b> {html.escape(name)} обнёс /общак и вынес <b>+{loot} б.</b> "
                f"(баланс: {bal} б.)!",
                parse_mode="HTML",
            )
        else:
            t_bal = await db.adjust_treasury(chat_id, cost)
            await callback.answer("🚨 Спалился! Ставка ушла в общак.")
            await callback.message.edit_text(
                f"🚨 <b>ПОВАЛ НАЛЁТА!</b> {html.escape(name)} спалился у сейфа и подарил <b>{cost} б.</b> "
                f"в /общак (казна: {t_bal} б.)!",
                parse_mode="HTML",
            )
    elif item == "hex":
        cost = 180
        if pts < cost:
            await callback.answer(f"Не хватает баллов! Нужно {cost} б., у тебя {pts}.", show_alert=True)
            return
        me_id = (await bot.get_me()).id
        cur = await db.conn.execute(
            """
            SELECT user_id, username, full_name FROM users
            WHERE chat_id = ? AND user_id != ? AND user_id != ?
              AND (trim(username) != '' OR trim(full_name) != '')
            ORDER BY points DESC LIMIT 6
            """,
            (chat_id, user_id, me_id),
        )
        rows = await cur.fetchall()
        if not rows:
            await callback.answer("В чате пока некого проклинать!", show_alert=True)
            return
        pick_rows = []
        for r in rows:
            u_lbl = f"@{r['username']}" if r["username"] else str(r["full_name"])
            pick_rows.append(
                [InlineKeyboardButton(text=f"🎯 {u_lbl[:28]}", callback_data=f"shop:hexpick:{user_id}:{int(r['user_id'])}")]
            )
        await callback.answer("Выбирай цель!")
        await callback.message.edit_text(
            f"🎯 <b>ТОЧЕЧНЫЙ СГЛАЗ БЕЗ СУДА (90 б.)</b>\nВыбери, на кого повесить клоуна/прослушку на 3 мин.:",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=pick_rows),
        )
    elif item == "hexpick" and len(parts) == 4:
        cost = 180
        if pts < cost:
            await callback.answer(f"Не хватает баллов! Нужно {cost} б., у тебя {pts}.", show_alert=True)
            return
        target_id = int(parts[3])
        t_prof = await db.get_user_profile(chat_id, target_id)
        t_name = (
            f"@{t_prof.username}"
            if t_prof and t_prof.username
            else (t_prof.full_name if t_prof else str(target_id))
        )
        await db.adjust_points(chat_id, user_id, -cost)
        curse_type = random.choice(["wiretap", "parrot"])
        c_lbl = "🤡 прослушку" if curse_type == "wiretap" else "🦜 режим клоуна"
        if await db.consume_reverse_card(chat_id, target_id):
            await db.set_curse(chat_id, user_id, curse_type, 3)
            await callback.answer("🃏 UNO REVERSE! Сглаз отскочил в тебя!")
            await callback.message.edit_text(
                f"🃏 <b>UNO REVERSE!</b> {html.escape(t_name)} отразил сглаз обратно — "
                f"{html.escape(name)} сам словил {c_lbl} на <b>3 мин.</b>!",
                parse_mode="HTML",
            )
            return
        await db.set_curse(chat_id, target_id, curse_type, 3)
        await callback.answer("🎯 Сглаз наложен!")
        await callback.message.edit_text(
            f"🎯 <b>СГЛАЗ БЕЗ СУДА!</b> {html.escape(name)} потратил <b>{cost} б.</b> "
            f"и повесил на {html.escape(t_name)} {c_lbl} на <b>3 мин.</b>!",
            parse_mode="HTML",
        )
    elif item == "roof":
        cost = 120
        if pts < cost:
            await callback.answer(f"Не хватает баллов! Нужно {cost} б., у тебя {pts}.", show_alert=True)
            return
        await db.adjust_points(chat_id, user_id, -cost)
        await db.grant_perk(chat_id, user_id, "judge_roof", minutes=120)
        await callback.answer("🎭 Крыша судьи активна на 2 часа!")
        await callback.message.edit_text(
            f"🎭 {html.escape(name)} купил <b>Крышу судьи на 2 часа</b> за {cost} б.!\n"
            f"<i>Весь срок бот впрягается за тебя в чате!</i>",
            parse_mode="HTML",
        )
    elif item == "barrel":
        cost = 150
        if chat_id in _BARRELS:
            await callback.answer("💣 В этом чате уже тикает пороховая бочка!", show_alert=True)
            return
        if pts < cost:
            await callback.answer(f"Не хватает баллов! Нужно {cost} б., у тебя {pts}.", show_alert=True)
            return
        await db.adjust_points(chat_id, user_id, -cost)
        _BARRELS[chat_id] = {
            "owner_id": user_id,
            "owner_name": name,
            "count": 0,
            "target": 10,
            "pot": 0,
        }
        await callback.answer("💣 Пороховая бочка поставлена!")
        await callback.message.edit_text(
            f"💣 <b>ПОРОХОВАЯ БОЧКА ЗАЛОЖЕНА!</b>\n"
            f"{html.escape(name)} зарядил бочку за <b>{cost} б.</b> — 10-е сообщение в чате рванёт прослушкой, "
            f"а весь банк (+18 б. за каждое сообщение) заберёт владелец!",
            parse_mode="HTML",
        )
    elif item == "dismiss":
        cost = 220
        open_case = await db.get_open_case_for_defendant(chat_id, user_id)
        if not open_case:
            await callback.answer("На тебя сейчас нет открытых дел в суде!", show_alert=True)
            return
        if pts < cost:
            await callback.answer(f"Не хватает баллов! Нужно {cost} б., у тебя {pts}.", show_alert=True)
            return
        await db.adjust_points(chat_id, user_id, -cost)
        await db.adjust_treasury(chat_id, cost // 2)
        await db.close_case(open_case.case_id, "dismissed")
        await _unmute_after_vote(bot, chat_id, user_id)
        if open_case.message_id:
            try:
                await bot.edit_message_caption(
                    chat_id=chat_id,
                    message_id=open_case.message_id,
                    caption=f"💼 <b>ДЕЛО #{open_case.case_id} РАЗВАЛИЛОСЬ!</b>\n"
                    f"Подсудимый {html.escape(name)} занёс <b>{cost} б.</b> — суд закрыл дело по процессуальной ошибке!",
                    parse_mode="HTML",
                    reply_markup=None,
                )
            except Exception:
                pass
        await callback.answer("💼 Дело закрыто!")
        await callback.message.edit_text(
            f"💼 {html.escape(name)} развалил дело <b>#{open_case.case_id}</b> за <b>{cost} б.</b>!",
            parse_mode="HTML",
        )
    elif item == "clean":
        cost = 1500
        if not prof or prof.convictions <= 0:
            await callback.answer("У тебя и так 0 судимостей в паспорте!", show_alert=True)
            return
        if pts < cost:
            await callback.answer(f"Не хватает баллов! Нужно {cost} б., у тебя {pts}.", show_alert=True)
            return
        await db.adjust_points(chat_id, user_id, -cost)
        await db.clear_convictions(chat_id, user_id)
        await callback.answer("🔄 Все судимости обнулены!")
        await callback.message.edit_text(
            f"🔄 <b>ЧИСТ ПЕРЕД ЗАКОНОМ!</b> {html.escape(name)} отдал <b>{cost} б.</b> "
            f"и полностью обнулил все свои судимости в /паспорт!",
            parse_mode="HTML",
        )
    elif item == "magnet":
        cost = 130
        if pts < cost:
            await callback.answer(f"Не хватает баллов! Нужно {cost} б., у тебя {pts}.", show_alert=True)
            return
        await db.adjust_points(chat_id, user_id, -cost)
        await db.grant_perk(chat_id, user_id, "points_magnet", minutes=60)
        await callback.answer("🧲 Магнит ×2 активирован на 1 час!")
        await callback.message.edit_text(
            f"🧲 {html.escape(name)} включил <b>Магнит баллов ×2 на 1 час</b> за {cost} б.!\n"
            f"<i>Сообщения приносят вдвое больше баллов (дневной кап увеличен до 240 б.).</i>",
            parse_mode="HTML",
        )
    elif item == "acquit3":
        cost = 150
        open_case = await db.get_open_case_for_defendant(chat_id, user_id)
        if not open_case:
            await callback.answer("На тебя сейчас нет открытых дел в суде!", show_alert=True)
            return
        if pts < cost:
            await callback.answer(f"Не хватает баллов! Нужно {cost} б., у тебя {pts}.", show_alert=True)
            return
        await db.adjust_points(chat_id, user_id, -cost)
        await db.adjust_treasury(chat_id, 40)
        await db.add_vote_boost(open_case.case_id, "acquit", weight=3)
        if open_case.message_id:
            try:
                counts = await db.get_vote_counts(open_case.case_id)
                await bot.edit_message_reply_markup(
                    chat_id=chat_id,
                    message_id=open_case.message_id,
                    reply_markup=_build_jury_keyboard(
                        open_case.case_id,
                        counts,
                        settings.bribe_cost,
                        settings.title_minutes,
                        settings.wiretap_minutes,
                    ),
                )
            except Exception:
                pass
        await callback.answer("⚖️ +3 голоса за Оправдать накручено!")
        await callback.message.edit_text(
            f"⚖️ {html.escape(name)} занёс адвокатам <b>{cost} б.</b> и подкрутил <b>+3 голоса за Оправдать</b> "
            f"в деле #{open_case.case_id}!",
            parse_mode="HTML",
        )
    elif item == "gift":
        cost = 90
        if pts < cost:
            await callback.answer(f"Не хватает баллов! Нужно {cost} б., у тебя {pts}.", show_alert=True)
            return
        me_id = (await bot.get_me()).id
        cur = await db.conn.execute(
            """
            SELECT user_id, username, full_name FROM users
            WHERE chat_id = ? AND user_id != ? AND user_id != ?
              AND (trim(username) != '' OR trim(full_name) != '')
            ORDER BY points DESC LIMIT 6
            """,
            (chat_id, user_id, me_id),
        )
        rows = await cur.fetchall()
        if not rows:
            await callback.answer("В чате пока некому дарить!", show_alert=True)
            return
        pick_rows = []
        for r in rows:
            u_lbl = f"@{r['username']}" if r["username"] else str(r["full_name"])
            pick_rows.append(
                [InlineKeyboardButton(text=f"🎁 {u_lbl[:28]}", callback_data=f"shop:giftpick:{user_id}:{int(r['user_id'])}")]
            )
        await callback.answer("Выбери получателя!")
        await callback.message.edit_text(
            f"🎁 <b>ПОДАРОК С ПОДВОХОМ (55 б.)</b>\n50% — +70 б. получателю, 50% — -40 б. и прослушка на 2 мин.!",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=pick_rows),
        )
    elif item == "giftpick" and len(parts) == 4:
        cost = 90
        if pts < cost:
            await callback.answer(f"Не хватает баллов! Нужно {cost} б., у тебя {pts}.", show_alert=True)
            return
        target_id = int(parts[3])
        t_prof = await db.get_user_profile(chat_id, target_id)
        t_name = (
            f"@{t_prof.username}"
            if t_prof and t_prof.username
            else (t_prof.full_name if t_prof else str(target_id))
        )
        await db.adjust_points(chat_id, user_id, -cost)
        if random.random() < 0.50:
            bal = await db.adjust_points(chat_id, target_id, 70)
            await callback.answer("🎁 Подарок оказался щедрым!")
            await callback.message.edit_text(
                f"🎁 <b>ЩЕДРЫЙ ПОДАРОК!</b> {html.escape(name)} отправил коробку {html.escape(t_name)} — "
                f"внутри оказалось <b>+70 б.</b> (баланс цели: {bal} б.)!",
                parse_mode="HTML",
            )
        else:
            if await db.consume_reverse_card(chat_id, target_id):
                await db.set_curse(chat_id, user_id, "wiretap", 2)
                await callback.answer("🃏 Карта Реверса! Подарок рванул у тебя в руках!")
                await callback.message.edit_text(
                    f"🃏 <b>UNO REVERSE!</b> {html.escape(t_name)} отбил подарок с подвохом — "
                    f"{html.escape(name)} сам словил прослушку на <b>2 мин.</b>!",
                    parse_mode="HTML",
                )
                return
            t_pts = t_prof.points if t_prof else 0
            fine = min(t_pts, 40)
            if fine > 0:
                await db.adjust_points(chat_id, target_id, -fine)
                await db.adjust_treasury(chat_id, fine)
            await db.set_curse(chat_id, target_id, "wiretap", 2)
            await callback.answer("💣 Подарок рванул!")
            await callback.message.edit_text(
                f"💣 <b>ПОДАРОК С ПОДВОХОМ!</b> {html.escape(t_name)} открыл коробку от {html.escape(name)} — "
                f"итог: <b>-{fine} б.</b> в общак и <b>прослушка на 2 мин.</b>!",
                parse_mode="HTML",
            )
    elif item == "doubleverdict":
        cost = 160
        if pts < cost:
            await callback.answer(f"Не хватает баллов! Нужно {cost} б., у тебя {pts}.", show_alert=True)
            return
        await db.adjust_points(chat_id, user_id, -cost)
        cnt = await db.grant_perk(chat_id, user_id, "double_verdict", charges=1)
        await callback.answer(f"⚖️ Двойной приговор куплен! В запасе: {cnt}")
        await callback.message.edit_text(
            f"⚖️ {html.escape(name)} купил <b>Двойной приговор</b> за {cost} б. (в запасе: {cnt})!\n"
            f"<i>На следующем твоём /суд срок кары и штраф при вине удваиваются!</i>",
            parse_mode="HTML",
        )
    elif item == "stealperk":
        cost = 180
        if pts < cost:
            await callback.answer(f"Не хватает баллов! Нужно {cost} б., у тебя {pts}.", show_alert=True)
            return
        candidates: list[tuple[int, str]] = []
        cur = await db.conn.execute("SELECT user_id FROM users WHERE chat_id = ? AND user_id != ?", (chat_id, user_id))
        for r in await cur.fetchall():
            vid = int(r["user_id"])
            if await db.get_reverse_cards(chat_id, vid) > 0:
                candidates.append((vid, "reverse"))
        for vid, ptype, _ in await db.list_chat_perk_holders(
            chat_id,
            ("court_immune", "rob_trap", "judge_roof", "points_magnet", "vote_x3"),
            exclude_user_id=user_id,
        ):
            candidates.append((vid, ptype))
        if not candidates:
            await callback.answer("🃏 Сейчас ни у кого в чате нет активных перков для кражи!", show_alert=True)
            return
        vid, ptype = random.choice(candidates)
        v_prof = await db.get_user_profile(chat_id, vid)
        v_name = f"@{v_prof.username}" if v_prof and v_prof.username else (v_prof.full_name if v_prof else str(vid))
        await db.adjust_points(chat_id, user_id, -cost)
        perk_lbl = ""
        if ptype == "reverse":
            await db.consume_reverse_card(chat_id, vid)
            await db.add_reverse_card(chat_id, user_id, 1)
            perk_lbl = "🃏 Карту Реверса"
        elif ptype == "court_immune":
            await db.consume_perk(chat_id, vid, "court_immune")
            await db.grant_perk(chat_id, user_id, "court_immune", minutes=30)
            perk_lbl = "🛡 Иммунитет от /суд (30м)"
        elif ptype == "rob_trap":
            await db.consume_perk(chat_id, vid, "rob_trap")
            await db.grant_perk(chat_id, user_id, "rob_trap", minutes=120)
            perk_lbl = "🪤 Капкан от воров (2ч)"
        elif ptype == "judge_roof":
            await db.consume_perk(chat_id, vid, "judge_roof")
            await db.grant_perk(chat_id, user_id, "judge_roof", minutes=120)
            perk_lbl = "🎭 Крышу судьи (2ч)"
        elif ptype == "points_magnet":
            await db.consume_perk(chat_id, vid, "points_magnet")
            await db.grant_perk(chat_id, user_id, "points_magnet", minutes=60)
            perk_lbl = "🧲 Магнит баллов ×2 (1ч)"
        else:
            await db.consume_perk(chat_id, vid, "vote_x3")
            await db.grant_perk(chat_id, user_id, "vote_x3", charges=1)
            perk_lbl = "⚡ Усилитель голоса ×3"
        await callback.answer("🃏 Перк украден!")
        await callback.message.edit_text(
            f"🃏 <b>КРАЖА ПЕРКА!</b> {html.escape(name)} за <b>{cost} б.</b> стащил у {html.escape(v_name)} "
            f"<b>{perk_lbl}</b>!",
            parse_mode="HTML",
        )
    elif item == "mark":
        cost = 180
        if pts < cost:
            await callback.answer(f"Не хватает баллов! Нужно {cost} б., у тебя {pts}.", show_alert=True)
            return
        me_id = (await bot.get_me()).id
        cur = await db.conn.execute(
            """
            SELECT user_id, username, full_name FROM users
            WHERE chat_id = ? AND user_id != ? AND user_id != ?
              AND (trim(username) != '' OR trim(full_name) != '')
            ORDER BY points DESC LIMIT 6
            """,
            (chat_id, user_id, me_id),
        )
        rows = await cur.fetchall()
        if not rows:
            await callback.answer("В чате пока некого метить!", show_alert=True)
            return
        pick_rows = []
        for r in rows:
            u_lbl = f"@{r['username']}" if r["username"] else str(r["full_name"])
            pick_rows.append(
                [InlineKeyboardButton(text=f"🧨 {u_lbl[:28]}", callback_data=f"shop:markpick:{user_id}:{int(r['user_id'])}")]
            )
        await callback.answer("Выбирай цель!")
        await callback.message.edit_text(
            f"🧨 <b>ЧЁРНАЯ МЕТКА (180 б.)</b>\nВыбери, у кого 1 час половина доходов будет уходить в /общак:",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=pick_rows),
        )
    elif item == "markpick" and len(parts) == 4:
        cost = 180
        if pts < cost:
            await callback.answer(f"Не хватает баллов! Нужно {cost} б., у тебя {pts}.", show_alert=True)
            return
        target_id = int(parts[3])
        t_prof = await db.get_user_profile(chat_id, target_id)
        t_name = (
            f"@{t_prof.username}"
            if t_prof and t_prof.username
            else (t_prof.full_name if t_prof else str(target_id))
        )
        await db.adjust_points(chat_id, user_id, -cost)
        if await db.consume_reverse_card(chat_id, target_id):
            await db.grant_perk(chat_id, user_id, "black_mark", minutes=60)
            await callback.answer("🃏 Карта Реверса! Метка отскочила в тебя!")
            await callback.message.edit_text(
                f"🃏 <b>UNO REVERSE!</b> {html.escape(t_name)} отбил Чёрную метку — "
                f"теперь 1 час половина доходов {html.escape(name)} утекает в /общак!",
                parse_mode="HTML",
            )
            return
        await db.grant_perk(chat_id, target_id, "black_mark", minutes=60)
        await callback.answer("🧨 Чёрная метка повешена!")
        await callback.message.edit_text(
            f"🧨 <b>ЧЁРНАЯ МЕТКА!</b> {html.escape(name)} повесил метку на {html.escape(t_name)} на <b>1 час</b> — "
            f"половина его доходов теперь утекает в /общак!",
            parse_mode="HTML",
        )
    elif item == "shield3d":
        cost = 500
        if pts < cost:
            await callback.answer(f"Не хватает баллов! Нужно {cost} б., у тебя {pts}.", show_alert=True)
            return
        await db.adjust_points(chat_id, user_id, -cost)
        await db.grant_perk(chat_id, user_id, "rob_trap", minutes=72 * 60)
        await db.grant_perk(chat_id, user_id, "court_immune", minutes=24 * 60)
        await callback.answer("🔰 Премиум-страховка активирована!")
        await callback.message.edit_text(
            f"🔰 <b>ПРЕМИУМ-СТРАХОВКА!</b> {html.escape(name)} оформил защиту за <b>{cost} б.</b>:\n"
            f"• 🪤 Капкан от воров/хакеров на <b>3 дня</b>\n"
            f"• 🛡 Иммунитет от /суд на <b>24 часа</b>",
            parse_mode="HTML",
        )
    elif item == "vip_status":
        cost = 700
        if pts < cost:
            await callback.answer(f"Не хватает баллов! Нужно {cost} б., у тебя {pts}.", show_alert=True)
            return
        await db.adjust_points(chat_id, user_id, -cost)
        await db.grant_perk(chat_id, user_id, "vip_status", minutes=7 * 24 * 60)
        await callback.answer("👑 Статус «Теневой Магнат» выдан на 7 дней!")
        await callback.message.edit_text(
            f"👑 <b>ТЕНЕВОЙ МАГНАТ!</b> {html.escape(name)} купил VIP-статус на <b>7 дней</b> за <b>{cost} б.</b>:\n"
            f"• 0% комиссия на /передать\n"
            f"• Элитный бейдж в /баланс",
            parse_mode="HTML",
        )


LOTTO_ENTRY_COST = 15
_LOTTO_SEQ = 0
_ACTIVE_LOTTOS: dict[int, dict[str, object]] = {}


def _lotto_kb(lotto_id: int, count: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"🎟 Войти в котёл ({LOTTO_ENTRY_COST} б.) • {count} чел.",
                    callback_data=f"lotto:join:{lotto_id}",
                )
            ]
        ]
    )


async def _finish_lottery(bot: Bot, db: Database, lotto_id: int) -> None:
    await asyncio.sleep(30)
    lotto = _ACTIVE_LOTTOS.pop(lotto_id, None)
    if not lotto:
        return
    chat_id = int(lotto["chat_id"])
    msg_id = int(lotto["message_id"])
    players: dict[int, str] = lotto["players"]  # type: ignore[assignment]

    if not players:
        text = "🎟 <b>ЛОТЕРЕЯ ЗАКРЫТА</b>\nНикто не зашёл в котёл."
    elif len(players) == 1:
        uid, uname = next(iter(players.items()))
        await db.adjust_points(chat_id, uid, LOTTO_ENTRY_COST)
        text = (
            f"🎟 <b>ЛОТЕРЕЯ ОТМЕНЕНА</b>\n"
            f"Зашёл только {html.escape(uname)} — вернул ему {LOTTO_ENTRY_COST} б."
        )
    else:
        win_id, win_name = random.choice(list(players.items()))
        pot = len(players) * LOTTO_ENTRY_COST
        bal = await db.adjust_points(chat_id, win_id, pot)
        text = (
            f"🎉 <b>РЕЗУЛЬТАТЫ ЛОТЕРЕИ!</b>\n"
            f"👥 Участников: {len(players)} | 💰 Банк: <b>{pot} б.</b>\n"
            f"🏆 Победитель: <b>{html.escape(win_name)}</b> забирает всё! (баланс: {bal} б.)"
        )

    try:
        await bot.edit_message_text(
            chat_id=chat_id, message_id=msg_id, text=text, parse_mode="HTML"
        )
    except Exception:
        await bot.send_message(chat_id, text, parse_mode="HTML")


@router.message(Command("лотерея", "lottery", "котёл"))
async def cmd_lottery(message: Message, bot: Bot, db: Database) -> None:
    global _LOTTO_SEQ
    if not message.from_user:
        return
    if message.chat.type in ("group", "supergroup") and not is_root_user(message.from_user):
        member = await bot.get_chat_member(message.chat.id, message.from_user.id)
        if member.status not in ("administrator", "creator"):
            await message.reply("🎟 Запускать лотерею может только админ чата!")
            return
    _LOTTO_SEQ += 1
    lid = _LOTTO_SEQ
    sent = await message.reply(
        f"🎟 <b>ОБЩАЯ ЛОТЕРЕЯ ЧАТА!</b>\n"
        f"Вход: <b>{LOTTO_ENTRY_COST} б.</b> • Розыгрыш через <b>30 сек.</b>\n"
        f"Жми кнопку ниже, чтобы залететь в котёл!",
        parse_mode="HTML",
        reply_markup=_lotto_kb(lid, 0),
    )
    _ACTIVE_LOTTOS[lid] = {
        "chat_id": message.chat.id,
        "message_id": sent.message_id,
        "players": {},
    }
    asyncio.create_task(_finish_lottery(bot, db, lid))


@router.callback_query(F.data.startswith("lotto:join:"))
async def cb_lottery_join(callback: CallbackQuery, db: Database) -> None:
    if not callback.data or not callback.from_user or not callback.message:
        return
    lid = int(callback.data.split(":")[2])
    lotto = _ACTIVE_LOTTOS.get(lid)
    if not lotto:
        await callback.answer("Эта лотерея уже закончилась!", show_alert=True)
        return

    chat_id = int(lotto["chat_id"])
    user = callback.from_user
    players: dict[int, str] = lotto["players"]  # type: ignore[assignment]
    if user.id in players:
        await callback.answer("Ты уже в котле, жди розыгрыша!", show_alert=True)
        return

    await db.upsert_user(chat_id, user.id, user.username or "", user.full_name)
    prof = await db.get_user_profile(chat_id, user.id)
    have = prof.points if prof else 0
    if have < LOTTO_ENTRY_COST:
        await callback.answer(
            f"Нищеброд! Вход {LOTTO_ENTRY_COST} б., у тебя {have}.", show_alert=True
        )
        return

    await db.adjust_points(chat_id, user.id, -LOTTO_ENTRY_COST)
    players[user.id] = _display_name(user.username, user.full_name)
    try:
        await callback.message.edit_reply_markup(
            reply_markup=_lotto_kb(lid, len(players))
        )
    except Exception:
        pass
    await callback.answer(f"Ты в игре! (-{LOTTO_ENTRY_COST} б.)")


@router.message(Command("эпитафия", "rip"))
async def cmd_epitaph(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    target = await _resolve_target(message, bot, db)
    if target:
        target_id, name = target
    elif message.from_user:
        target_id = message.from_user.id
        name = _display_name(message.from_user.username, message.from_user.full_name)
        await db.upsert_user(
            chat_id, target_id, message.from_user.username or "", message.from_user.full_name
        )
    else:
        return

    quotes = await db.get_user_message_archive(chat_id, target_id, limit=15)
    context = await db.get_user_context(chat_id, target_id, limit=15)
    epitaph = await brain.generate_epitaph(name, quotes, context)
    ava_bytes = await _fetch_avatar_bytes(bot, target_id)
    img = generate_tombstone(ava_bytes, name, epitaph)

    await message.answer_photo(
        photo=BufferedInputFile(img, filename="rip.png"),
        caption=f"🪦 <b>Светлая память (почти) // {html.escape(name)}</b>",
        parse_mode="HTML",
    )


HACK_COST = 20
_HACK_LAST: dict[tuple[int, int], float] = {}


@router.message(Command("взлом", "hack"))
async def cmd_hack(message: Message, bot: Bot, db: Database) -> None:
    if not message.from_user:
        return
    chat_id = message.chat.id
    hacker = message.from_user
    h_name = _display_name(hacker.username, hacker.full_name)
    await db.upsert_user(chat_id, hacker.id, hacker.username or "", hacker.full_name)

    target = await _resolve_target(message, bot, db)
    if not target:
        await message.reply(
            "💻 Реплайни <code>/взлом</code> на кента или напиши <code>/взлом @user</code>!",
            parse_mode="HTML",
        )
        return

    t_id, t_name = target
    me = await bot.get_me()
    if t_id == hacker.id or t_id == me.id:
        await message.reply("💻 Себя или судью взломать нельзя, мамкин хакер.")
        return

    now = time.monotonic()
    h_key = (chat_id, hacker.id)
    if now - _HACK_LAST.get(h_key, 0.0) < 180:
        left = int(180 - (now - _HACK_LAST[h_key]))
        await message.reply(f"💻 IP-адрес ещё палится! Жди {left} сек. до нового взлома.")
        return

    h_prof = await db.get_user_profile(chat_id, hacker.id)
    if not h_prof or h_prof.points < HACK_COST:
        have = h_prof.points if h_prof else 0
        await message.reply(f"💻 На софт для взлома нужно {HACK_COST} б., у тебя {have}.")
        return

    _HACK_LAST[h_key] = now
    await db.adjust_points(chat_id, hacker.id, -HACK_COST, reason="Взлом: софт")

    if await db.consume_perk(chat_id, t_id, "rob_trap"):
        h_after = await db.get_user_profile(chat_id, hacker.id)
        penalty = min(h_after.points if h_after else 0, 25)
        if penalty > 0:
            await db.adjust_points(chat_id, hacker.id, -penalty, reason="Капкан при взломе")
            await db.adjust_points(chat_id, t_id, penalty, reason="Капкан: штраф хакера")
        await message.reply(
            f"🪤 <b>КАПКАН НА ВЗЛОМ!</b> {html.escape(h_name)} полез в базу {html.escape(t_name)} "
            f"и подорвался на <b>-{penalty} б.</b> в пользу цели!",
            parse_mode="HTML",
        )
        return

    if random.random() < 0.40:
        t_prof = await db.get_user_profile(chat_id, t_id)
        steal = min(t_prof.points if t_prof else 0, random.randint(30, 50))
        if steal > 0:
            await db.adjust_points(chat_id, t_id, -steal, reason=f"Взломал {h_name}")
            await db.adjust_points(chat_id, hacker.id, steal, reason=f"Взлом {t_name}")
        quotes = await db.get_user_old_quotes(chat_id, t_id, limit=1)
        leak = f"«{html.escape(quotes[0])}»" if quotes else "<i>[архив пуст, но он явно что-то скрывает]</i>"
        await message.reply(
            f"💻 <b>ВЗЛОМ УДАЛСЯ!</b>\n"
            f"{html.escape(h_name)} пробил защиту {html.escape(t_name)}, украл <b>{steal} б.</b> "
            f"и слил старую переписку:\n\n💬 {leak}",
            parse_mode="HTML",
        )
    else:
        await db.adjust_treasury(chat_id, HACK_COST)
        await message.reply(
            f"🛡 <b>АНТИВИРУС СРАБОТАЛ!</b>\n"
            f"{html.escape(h_name)} спалился при попытке взломать {html.escape(t_name)} "
            f"и сжёг <b>{HACK_COST} б.</b> (ушли в /общак)!",
            parse_mode="HTML",
        )


@router.message(Command("атмосфера", "климат", "weather"))
async def cmd_atmosphere(
    message: Message, db: Database, brain: TribunalBrain
) -> None:
    context = await db.get_recent_context(message.chat.id, limit=100)
    if len(context) < 5:
        await message.reply("🌦 В чате пока штиль — слишком мало сообщений для прогноза!")
        return

    forecast = await brain.analyze_atmosphere(context)
    await message.reply(
        f"🌦 <b>МЕТЕОСВОДКА ЧАТА (по последним {len(context)} сообщ.)</b>\n\n{html.escape(forecast)}",
        parse_mode="HTML",
    )


@router.message(Command("анекдот", "joke"))
async def cmd_anecdote(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    chat_id = message.chat.id
    me = await bot.get_me()
    context_rows = await db.get_recent_context_with_ids(chat_id, limit=25)
    recent_authors = list({
        int(r["user_id"]): str(r["username"])
        for r in context_rows
        if int(r["user_id"]) != me.id
    }.values())
    if len(recent_authors) >= 2:
        heroes = random.sample(recent_authors, 2)
    else:
        users = await db.get_two_random_users(chat_id, exclude_ids=(me.id,))
        heroes = [u[1] for u in users]
    if not heroes and message.from_user:
        heroes = [_display_name(message.from_user.username, message.from_user.full_name)]

    context = [{"username": str(r["username"]), "text": str(r["text"])} for r in context_rows]
    anecdote = await brain.generate_anecdote(heroes, context)
    await message.reply(
        f"😂 <b>АНЕКДОТ ДНЯ ИЗ ЧАТА:</b>\n\n{html.escape(anecdote)}",
        parse_mode="HTML",
    )


@router.message(Command("резюме", "hh", "resume"))
async def cmd_resume(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    target = await _resolve_target(message, bot, db)
    if target:
        target_id, name = target
    elif message.from_user:
        target_id = message.from_user.id
        name = _display_name(message.from_user.username, message.from_user.full_name)
        await db.upsert_user(
            chat_id, target_id, message.from_user.username or "", message.from_user.full_name
        )
    else:
        return

    archive_quotes = await db.get_user_message_archive(chat_id, target_id, limit=30)
    saved_quotes = await db.get_user_saved_quote_texts(chat_id, target_id, limit=8)
    quotes = list(dict.fromkeys([*saved_quotes, *archive_quotes]))
    context = await db.get_user_context(chat_id, target_id, limit=25)
    data = await brain.generate_resume(name, quotes, context)
    ava_bytes = await _fetch_avatar_bytes(bot, target_id)
    card = generate_resume_card(
        ava_bytes, name, data.salary, data.experience, data.skills, data.fired_reason
    )
    await message.answer_photo(
        photo=BufferedInputFile(card, filename="resume.png"),
        caption=f"💼 <b>Резюме {html.escape(name)} на hh.chat</b>",
        parse_mode="HTML",
    )


@router.message(Command("оскар", "oscar"))
async def cmd_oscar(
    message: Message, db: Database, brain: TribunalBrain
) -> None:
    context = await db.get_recent_context(message.chat.id, limit=80)
    if len(context) < 5:
        await message.reply("🏆 В чате пока маловато контента для премии «Оскар»!")
        return

    oscar_text = await brain.generate_oscar(context)
    await message.reply(
        f"🏆 <b>ПРЕМИЯ «ОСКАР ЧАТА» (по последним {len(context)} сообщ.)</b>\n\n{html.escape(oscar_text)}",
        parse_mode="HTML",
    )


_NICK_SEQ = 0
_NICK_VOTES: dict[int, dict[str, object]] = {}


def _nick_kb(nid: int, nicks: list[str], votes: dict[int, int]) -> InlineKeyboardMarkup:
    counts = [0, 0, 0]
    for idx in votes.values():
        if 0 <= idx < 3:
            counts[idx] += 1
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"{nicks[i]} ({counts[i]})",
                    callback_data=f"nick:{nid}:{i}",
                )
            ]
            for i in range(3)
        ]
    )


async def _finish_nick_vote(bot: Bot, db: Database, nid: int) -> None:
    await asyncio.sleep(30)
    sess = _NICK_VOTES.pop(nid, None)
    if not sess:
        return
    chat_id = int(sess["chat_id"])
    target_id = int(sess["target_id"])
    target_name = str(sess["target_name"])
    msg_id = int(sess["message_id"])
    nicks: list[str] = sess["nicks"]  # type: ignore[assignment]
    votes: dict[int, int] = sess["votes"]  # type: ignore[assignment]

    counts = [0, 0, 0]
    for idx in votes.values():
        counts[idx] += 1
    win_idx = max(range(3), key=lambda i: counts[i]) if votes else 0
    winner_nick = nicks[win_idx]

    await db.conn.execute(
        "UPDATE users SET title = ? WHERE chat_id = ? AND user_id = ?",
        (winner_nick, chat_id, target_id),
    )
    await db.conn.commit()

    text = (
        f"🏷 <b>ПОГОНЯЛО ВЫБРАНО!</b>\n"
        f"{html.escape(target_name)} теперь официально носит кличку: <b>«{html.escape(winner_nick)}»</b> "
        f"(записано в <code>/дело</code>)!"
    )
    try:
        await bot.edit_message_text(
            chat_id=chat_id, message_id=msg_id, text=text, parse_mode="HTML"
        )
    except Exception:
        await bot.send_message(chat_id, text, parse_mode="HTML")


@router.message(Command("погоняло", "кличка", "nick"))
async def cmd_nickname(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    global _NICK_SEQ
    chat_id = message.chat.id
    target = await _resolve_target(message, bot, db)
    if not target:
        await message.reply(
            "🏷 Реплайни <code>/погоняло</code> на кента или напиши <code>/погоняло @user</code>!",
            parse_mode="HTML",
        )
        return

    target_id, target_name = target
    quotes = await db.get_user_message_archive(chat_id, target_id, limit=15)
    nicks = await brain.generate_nicknames(target_name, quotes)

    _NICK_SEQ += 1
    nid = _NICK_SEQ
    votes: dict[int, int] = {}
    sent = await message.reply(
        f"🏷 <b>ВЫБИРАЕМ ПОГОНЯЛО ДЛЯ {html.escape(target_name)}</b>\n"
        f"⏳ Голосование идёт 30 сек. — победитель уйдёт в <code>/дело</code>:",
        parse_mode="HTML",
        reply_markup=_nick_kb(nid, nicks, votes),
    )
    _NICK_VOTES[nid] = {
        "chat_id": chat_id,
        "target_id": target_id,
        "target_name": target_name,
        "message_id": sent.message_id,
        "nicks": nicks,
        "votes": votes,
    }
    asyncio.create_task(_finish_nick_vote(bot, db, nid))


@router.callback_query(F.data.startswith("nick:"))
async def cb_nick_vote(callback: CallbackQuery) -> None:
    if not callback.data or not callback.from_user:
        return
    parts = callback.data.split(":")
    nid, idx = int(parts[1]), int(parts[2])
    sess = _NICK_VOTES.get(nid)
    if not sess:
        await callback.answer("Голосование уже закрыто!", show_alert=True)
        return
    votes: dict[int, int] = sess["votes"]  # type: ignore[assignment]
    nicks: list[str] = sess["nicks"]  # type: ignore[assignment]
    votes[callback.from_user.id] = idx
    await callback.answer(f"Голос за «{nicks[idx]}»!")
    if callback.message:
        try:
            await callback.message.edit_reply_markup(
                reply_markup=_nick_kb(nid, nicks, votes)
            )
        except Exception:
            pass


_TAX_LAST: dict[int, float] = {}


@router.message(Command("налог", "фнс", "tax"))
async def cmd_tax(message: Message, bot: Bot, db: Database) -> None:
    if not message.from_user:
        return
    if message.chat.type in ("group", "supergroup") and not is_root_user(message.from_user):
        member = await bot.get_chat_member(message.chat.id, message.from_user.id)
        if member.status not in ("administrator", "creator"):
            await message.reply("💼 Натравливать ФНС может только админ чата!")
            return
    chat_id = message.chat.id
    now = time.monotonic()
    last = _TAX_LAST.get(chat_id, 0.0)
    if now - last < 300:
        left = int(300 - (now - last))
        await message.reply(f"💼 Налоговая уже выезжала недавно! Следующая проверка через {left} сек.")
        return

    me = await bot.get_me()
    target = await _resolve_target(message, bot, db)
    richest, poorest = await db.get_tax_targets(chat_id, exclude_ids=(me.id,))

    if target:
        t_id, t_name = target
        prof = await db.get_user_profile(chat_id, t_id)
        t_pts = prof.points if prof else 0
    elif richest:
        t_id, t_name, t_pts = richest
    else:
        await message.reply("💼 В чате пока никого нет — проверять некого!")
        return

    _TAX_LAST[chat_id] = now
    if t_pts <= 150:
        await message.reply(
            f"💼 <b>ПРОВЕРКА ФНС</b>\n"
            f"Инспекция проверила счета {html.escape(t_name)} — там всего <b>{t_pts} б.</b> "
            f"Брать нехуй, отпущен по малоимущности!",
            parse_mode="HTML",
        )
        return

    tax_rate = 25 if t_pts >= 1000 else 20
    tax = max(10, (t_pts * tax_rate) // 100)
    new_bal = await db.adjust_points(chat_id, t_id, -tax, reason=f"Налог ФНС ({tax_rate}%)")
    recipients = [p for p in poorest if p[0] != t_id]
    if not recipients:
        t_bal = await db.adjust_treasury(chat_id, tax)
        await message.reply(
            f"💼 <b>НАЛОГ НА РОСКОШЬ ({tax_rate}%)!</b>\n"
            f"С {html.escape(t_name)} списано <b>{tax} б.</b> в /общак (казна: {t_bal} б., осталось у цели: {new_bal} б.).",
            parse_mode="HTML",
        )
        return

    share = max(1, tax // len(recipients))
    rec_lines: list[str] = []
    for r_id, r_name, _ in recipients:
        await db.adjust_points(chat_id, r_id, share)
        rec_lines.append(f"• {html.escape(r_name)} (+{share} б.)")

    await message.reply(
        f"💼 <b>НАЛОГ НА РОСКОШЬ (20%)!</b>\n"
        f"ФНС потрясла {html.escape(t_name)} и изъяла <b>{tax} б.</b> (осталось {new_bal} б.).\n"
        f"Раздали малоимущим чата:\n" + "\n".join(rec_lines),
        parse_mode="HTML",
    )


@router.message(Command("подкат", "rizz", "flirt"))
async def cmd_pickup(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    chat_id = message.chat.id
    me = await bot.get_me()
    target = await _resolve_target(message, bot, db)
    if target:
        t_id, name = target
    else:
        pair = await db.get_two_random_users(chat_id, exclude_ids=(me.id,))
        if not pair:
            await message.reply("💘 Не к кому подкатывать — в базе пока пусто!")
            return
        t_id, name = pair[0]

    quotes = await db.get_user_message_archive(chat_id, t_id, limit=12)
    context = await db.get_user_context(chat_id, t_id, limit=12)
    pickup = await brain.generate_pickup(name, quotes, context)
    await message.reply(
        f"💘 <b>ПОДКАТ ДЛЯ {html.escape(name)}:</b>\n\n<i>{html.escape(pickup)}</i>",
        parse_mode="HTML",
    )


@router.message(Command("срочно", "молния", "breaking"))
async def cmd_breaking(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    me = await bot.get_me()
    args_text = (message.text or "").split(maxsplit=1)
    extra = args_text[1].strip() if len(args_text) > 1 else ""

    context_rows = await db.get_recent_context_with_ids(chat_id, limit=25)
    context = [
        {"username": str(r["username"]), "text": str(r["text"])}
        for r in context_rows
    ]

    target = await _resolve_target(message, bot, db)
    if target:
        t_id, name = target
        topic = (
            message.reply_to_message.text or message.reply_to_message.caption or extra
            if message.reply_to_message
            else extra
        ) or "последние события и переписка в чате"
    else:
        recent_authors: dict[int, str] = {}
        for r in context_rows:
            uid = int(r["user_id"])
            if uid != me.id:
                recent_authors[uid] = str(r["username"])

        if recent_authors:
            t_id, name = random.choice(list(recent_authors.items()))
        else:
            pair = await db.get_two_random_users(chat_id, exclude_ids=(me.id,))
            if pair:
                t_id, name = pair[0]
            elif message.from_user:
                t_id = message.from_user.id
                name = _display_name(message.from_user.username, message.from_user.full_name)
            else:
                return
        topic = extra or "последние события и переписка в чате"

    headline, ticker = await brain.generate_breaking_news_text(name, topic, context)
    ava = await _fetch_avatar_bytes(bot, t_id)
    img = generate_breaking_news(ava, name, headline, ticker)
    await message.answer_photo(
        photo=BufferedInputFile(img, filename="breaking.png"),
        caption=f"📺 <b>ЭКСТРЕННЫЙ ВЫПУСК «ПЗДЦ TV»!</b>",
        parse_mode="HTML",
    )


@router.message(Command("таро", "tarot"))
async def cmd_tarot(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    target = await _resolve_target(message, bot, db)
    if target:
        t_id, name = target
    elif message.from_user:
        t_id = message.from_user.id
        name = _display_name(message.from_user.username, message.from_user.full_name)
        await db.upsert_user(
            chat_id, t_id, message.from_user.username or "", message.from_user.full_name
        )
    else:
        return

    quotes = await db.get_user_message_archive(chat_id, t_id, limit=12)
    card_name, prediction, is_rev = await brain.generate_tarot(name, quotes)
    ava = await _fetch_avatar_bytes(bot, t_id)
    img = generate_tarot_card(ava, name, card_name, is_reversed=is_rev)

    await message.answer_photo(
        photo=BufferedInputFile(img, filename="tarot.png"),
        caption=(
            f"🔮 <b>РАСКЛАД ТАРО // {html.escape(name)}</b>\n"
            f"🃏 <b>Карта:</b> {html.escape(card_name)}"
            f"{' (перевёрнутая)' if is_rev else ''}\n\n"
            f"<i>{html.escape(prediction)}</i>"
        ),
        parse_mode="HTML",
    )


@router.message(Command("консилиум", "consilium"))
async def cmd_consilium(
    message: Message, db: Database, brain: TribunalBrain
) -> None:
    if not message.from_user:
        return
    parts = (message.text or "").split(maxsplit=1)
    problem = parts[1].strip() if len(parts) > 1 else ""
    if not problem and message.reply_to_message:
        problem = (
            message.reply_to_message.text or message.reply_to_message.caption or ""
        ).strip()
    if not problem:
        await message.reply(
            "🩺 Опиши проблему, например: <code>/консилиум не могу уснуть</code> или реплаем!",
            parse_mode="HTML",
        )
        return

    name = _display_name(message.from_user.username, message.from_user.full_name)
    context = await db.get_recent_context(message.chat.id, limit=6)
    advice = await brain.generate_consilium(name, problem, context)

    await message.reply(
        f"🩺 <b>КОНСИЛИУМ ЭКСПЕРТОВ ДЛЯ {html.escape(name)}:</b>\n\n{html.escape(advice)}",
        parse_mode="HTML",
    )


@router.message(Command("стартап", "startup"))
async def cmd_startup(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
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
            await message.reply("🚀 Маловато людей в базе чата для стартапа!")
            return
        (id1, name1), (id2, name2) = pair[0], pair[1]

    q1 = await db.get_user_message_archive(chat_id, id1, limit=10)
    q2 = await db.get_user_message_archive(chat_id, id2, limit=10)
    context = await db.get_recent_context(chat_id, limit=8)
    pitch = await brain.generate_startup(name1, name2, q1, q2, context)

    await message.reply(
        f"🚀 <b>СТАРТАП-ИНКУБАТОР ЧАТА</b>\n"
        f"🤝 Фаундеры: {html.escape(name1)} & {html.escape(name2)}\n\n"
        f"{html.escape(pitch)}",
        parse_mode="HTML",
    )


@router.message(Command("дворянин", "noble"))
async def cmd_noble(message: Message, brain: TribunalBrain) -> None:
    if not message.from_user:
        return
    if message.reply_to_message and message.reply_to_message.from_user:
        target = message.reply_to_message.from_user
        name = _display_name(target.username, target.full_name)
        text = (
            message.reply_to_message.text or message.reply_to_message.caption or ""
        ).strip()
        reply_id = message.reply_to_message.message_id
    else:
        parts = (message.text or "").split(maxsplit=1)
        text = parts[1].strip() if len(parts) > 1 else ""
        name = _display_name(message.from_user.username, message.from_user.full_name)
        reply_id = message.message_id

    if not text:
        await message.reply(
            "🎩 Реплайни <code>/дворянин</code> на сообщение или напиши <code>/дворянин текст</code>!",
            parse_mode="HTML",
        )
        return

    noble_text = await brain.to_noble_russian(name, text)
    await message.reply(
        f"🎩 <b>{html.escape(name)} изволил молвить:</b>\n\n<i>«{html.escape(noble_text)}»</i>",
        parse_mode="HTML",
        reply_to_message_id=reply_id,
    )


@router.message(Command("тост", "toast"))
async def cmd_toast(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    chat_id = message.chat.id
    target = await _resolve_target(message, bot, db)
    if target:
        t_id, name = target
    elif message.from_user:
        t_id = message.from_user.id
        name = _display_name(message.from_user.username, message.from_user.full_name)
    else:
        return

    quotes = await db.get_user_message_archive(chat_id, t_id, limit=10)
    context = await db.get_user_context(chat_id, t_id, limit=12)
    toast = await brain.generate_toast(name, quotes, context)
    await message.reply(
        f"🥂 <b>ТОСТ ЗА {html.escape(name)}:</b>\n\n<i>{html.escape(toast)}</i>",
        parse_mode="HTML",
    )


@router.message(Command("скан", "рентген", "scan"))
async def cmd_scan(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    chat_id = message.chat.id
    target = await _resolve_target(message, bot, db)
    if target:
        t_id, name = target
    elif message.from_user:
        t_id = message.from_user.id
        name = _display_name(message.from_user.username, message.from_user.full_name)
    else:
        return

    quotes = await db.get_user_message_archive(chat_id, t_id, limit=15)
    scan = await brain.generate_scan(name, quotes)
    await message.reply(
        f"🩻 <b>РЕНТГЕН СОСТОЯНИЯ // {html.escape(name)}:</b>\n\n{html.escape(scan)}",
        parse_mode="HTML",
    )


@router.message(Command("кино", "movie", "фильм"))
async def cmd_movie(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    chat_id = message.chat.id
    me = await bot.get_me()
    context_rows = await db.get_recent_context_with_ids(chat_id, limit=25)
    recent_authors = list({
        int(r["user_id"]): str(r["username"])
        for r in context_rows
        if int(r["user_id"]) != me.id
    }.values())
    if len(recent_authors) >= 2:
        heroes = random.sample(recent_authors, 2)
    else:
        users = await db.get_two_random_users(chat_id, exclude_ids=(me.id,))
        heroes = [u[1] for u in users]
    if not heroes and message.from_user:
        heroes = [_display_name(message.from_user.username, message.from_user.full_name)]

    context = [{"username": str(r["username"]), "text": str(r["text"])} for r in context_rows]
    movie = await brain.generate_movie(heroes, context)
    await message.reply(
        f"🎬 <b>СКОРО В КИНОТЕАТРАХ ЧАТА:</b>\n\n{html.escape(movie)}",
        parse_mode="HTML",
    )


@router.message(Command("проклятие", "curse"))
async def cmd_curse(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    target = await _resolve_target(message, bot, db)
    if target:
        _, name = target
    elif message.from_user:
        name = _display_name(message.from_user.username, message.from_user.full_name)
    else:
        return

    target_text = (
        (message.reply_to_message.text or message.reply_to_message.caption or "").strip()
        if message.reply_to_message
        else "за всё хорошее"
    ) or "за всё хорошее"
    curse = await brain.generate_curse_text(name, target_text)
    await message.reply(
        f"🪄 <b>БЫТОВОЕ ПРОКЛЯТИЕ // {html.escape(name)}:</b>\n\n<i>{html.escape(curse)}</i>",
        parse_mode="HTML",
        reply_to_message_id=(
            message.reply_to_message.message_id
            if message.reply_to_message
            else message.message_id
        ),
    )


@router.message(Command("книга", "биография", "book"))
async def cmd_book(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    target = await _resolve_target(message, bot, db)
    if target:
        t_id, name = target
    elif message.from_user:
        t_id = message.from_user.id
        name = _display_name(message.from_user.username, message.from_user.full_name)
    else:
        return

    quotes = await db.get_user_message_archive(chat_id, t_id, limit=15)
    title, subtitle, blurb = await brain.generate_book(name, quotes)
    ava = await _fetch_avatar_bytes(bot, t_id)
    cover = generate_book_cover(ava, name, title, subtitle)

    await message.answer_photo(
        photo=BufferedInputFile(cover, filename="book.png"),
        caption=(
            f"📕 <b>НОВЫЙ БЕСТСЕЛЛЕР: «{html.escape(title)}»</b>\n"
            f"✍️ Автор: {html.escape(name)}\n\n"
            f"<i>{html.escape(blurb)}</i>"
        ),
        parse_mode="HTML",
    )


@router.message(Command("послать", "sendoff"))
async def cmd_sendoff(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    target = await _resolve_target(message, bot, db)
    if target:
        _, name = target
    elif message.from_user:
        name = _display_name(message.from_user.username, message.from_user.full_name)
    else:
        return

    target_text = (
        (message.reply_to_message.text or message.reply_to_message.caption or "").strip()
        if message.reply_to_message
        else "просто бесит"
    ) or "просто бесит"
    sendoff = await brain.generate_sendoff(name, target_text)
    await message.reply(
        f"👋 <b>ПОСЫЛ ДЛЯ {html.escape(name)}:</b>\n\n{html.escape(sendoff)}",
        parse_mode="HTML",
        reply_to_message_id=(
            message.reply_to_message.message_id
            if message.reply_to_message
            else message.message_id
        ),
    )


_WYR_SEQ = 0
_WYR_GAMES: dict[int, dict[str, object]] = {}


def _wyr_kb(wid: int, opt_a: str, opt_b: str, votes: dict[int, str]) -> InlineKeyboardMarkup:
    ca = sum(1 for v in votes.values() if v == "A")
    cb = sum(1 for v in votes.values() if v == "B")
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"🅰️ {opt_a} ({ca})", callback_data=f"wyr:{wid}:A")],
            [InlineKeyboardButton(text=f"🅱️ {opt_b} ({cb})", callback_data=f"wyr:{wid}:B")],
        ]
    )


@router.message(Command("выбор", "wyr"))
async def cmd_wyr(message: Message, brain: TribunalBrain) -> None:
    global _WYR_SEQ
    opt_a, opt_b = await brain.generate_would_you_rather()
    _WYR_SEQ += 1
    wid = _WYR_SEQ
    votes: dict[int, str] = {}
    _WYR_GAMES[wid] = {"a": opt_a, "b": opt_b, "votes": votes}

    await message.reply(
        "⚖️ <b>ЧТО БЫ ТЫ ВЫБРАЛ?</b>\nЖми свой вариант:",
        parse_mode="HTML",
        reply_markup=_wyr_kb(wid, opt_a, opt_b, votes),
    )


@router.callback_query(F.data.startswith("wyr:"))
async def cb_wyr(callback: CallbackQuery) -> None:
    if not callback.data or not callback.from_user:
        return
    parts = callback.data.split(":")
    wid, choice = int(parts[1]), parts[2]
    game = _WYR_GAMES.get(wid)
    if not game:
        await callback.answer("Голосование устарело!", show_alert=True)
        return
    votes: dict[int, str] = game["votes"]  # type: ignore[assignment]
    votes[callback.from_user.id] = choice
    await callback.answer(f"Выбран вариант {choice}!")
    if callback.message:
        try:
            await callback.message.edit_reply_markup(
                reply_markup=_wyr_kb(wid, str(game["a"]), str(game["b"]), votes)
            )
        except Exception:
            pass


@router.message(Command("рецепт", "recipe"))
async def cmd_recipe(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    chat_id = message.chat.id
    target = await _resolve_target(message, bot, db)
    if target:
        t_id, name = target
    elif message.from_user:
        t_id = message.from_user.id
        name = _display_name(message.from_user.username, message.from_user.full_name)
    else:
        return

    quotes = await db.get_user_message_archive(chat_id, t_id, limit=12)
    recipe = await brain.generate_recipe(name, quotes)
    await message.reply(
        f"👨‍🍳 <b>ФИРМЕННОЕ БЛЮДО ОТ ШЕФА // {html.escape(name)}:</b>\n\n{html.escape(recipe)}",
        parse_mode="HTML",
    )


@router.message(Command("штраф", "fine"))
async def cmd_fine(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    me = await bot.get_me()
    context_rows = await db.get_recent_context_with_ids(chat_id, limit=25)
    context = [
        {"username": str(r["username"]), "text": str(r["text"])}
        for r in context_rows
    ]

    target = await _resolve_target(message, bot, db)
    if target:
        t_id, name = target
    else:
        recent_authors: dict[int, str] = {}
        for r in context_rows:
            uid = int(r["user_id"])
            if uid != me.id:
                recent_authors[uid] = str(r["username"])
        if recent_authors:
            t_id, name = random.choice(list(recent_authors.items()))
        elif message.from_user:
            t_id = message.from_user.id
            name = _display_name(message.from_user.username, message.from_user.full_name)
        else:
            return

    target_text = ""
    if message.reply_to_message:
        target_text = (message.reply_to_message.text or message.reply_to_message.caption or "").strip()
    if not target_text:
        for r in reversed(context_rows):
            if int(r["user_id"]) == t_id:
                target_text = str(r["text"]).strip()
                break
    if not target_text:
        target_text = "нарушение общественного порядка в чате"

    now = time.monotonic()
    f_key = (chat_id, t_id)
    last_fine = _FINE_TARGET_LAST.get(f_key, 0.0)
    if now - last_fine < FINE_TARGET_COOLDOWN_SEC:
        left = int(FINE_TARGET_COOLDOWN_SEC - (now - last_fine))
        await message.reply(
            f"🚓 Инспектор уже оформлял {html.escape(name)}! Повторный штраф возможен через {left} сек.",
            parse_mode="HTML",
        )
        return

    user_ctx = await db.get_user_context(chat_id, t_id, limit=15)
    violation, amount = await brain.generate_fine(name, target_text, user_ctx)
    _FINE_TARGET_LAST[f_key] = now

    reverse_note = ""
    if message.from_user and t_id != message.from_user.id:
        if await db.consume_reverse_card(chat_id, t_id):
            orig_name = name
            t_id = message.from_user.id
            await db.upsert_user(
                chat_id, t_id, message.from_user.username or "", message.from_user.full_name
            )
            name = _display_name(message.from_user.username, message.from_user.full_name)
            reverse_note = f"🃏 <b>UNO REVERSE!</b> {html.escape(orig_name)} отразил штраф обратно на {html.escape(name)}!\n"

    target_prof = await db.get_user_profile(chat_id, t_id)
    actual_fine = min(target_prof.points, amount) if target_prof and target_prof.points > 0 else 0
    if actual_fine > 0:
        await db.adjust_points(chat_id, t_id, -actual_fine)
        treasury_bal = await db.adjust_treasury(chat_id, actual_fine)
        paid_note = f"💸 Списано <b>{actual_fine} б.</b> в /общак (казна: {treasury_bal} б.)"
    else:
        paid_note = "💸 На балансе 0 б. — записано в долг"

    ticket = generate_fine_ticket(name, violation, amount)

    await message.answer_photo(
        photo=BufferedInputFile(ticket, filename="fine.png"),
        caption=(
            f"{reverse_note}"
            f"🚓 <b>Постановление для {html.escape(name)}:</b> {html.escape(violation)} ({amount} б.)\n"
            f"{paid_note}"
        ),
        parse_mode="HTML",
        reply_to_message_id=(
            message.reply_to_message.message_id
            if message.reply_to_message
            else message.message_id
        ),
    )


def _fmt_wait_left(seconds_left: int) -> str:
    hrs = seconds_left // 3600
    mins = (seconds_left % 3600 + 59) // 60
    if hrs > 0:
        return f"{hrs} ч. {mins} мин."
    return f"{max(1, mins)} мин."


@router.message(Command("бонус", "дейли", "зарплата", "daily"))
async def cmd_daily_bonus(message: Message, db: Database) -> None:
    if not message.from_user:
        return
    chat_id = message.chat.id
    user = message.from_user
    await db.upsert_user(chat_id, user.id, user.username or "", user.full_name)
    claimed, left, reward, streak, bal, poverty = await db.claim_daily_bonus(chat_id, user.id)
    if not claimed:
        await message.reply(
            f"⏳ Рано! Следующий ежедневный бонус можно забрать через <b>{_fmt_wait_left(left)}</b>.\n"
            f"🔥 Текущий стрик: <b>{streak} дн.</b> | 💰 Баланс: <b>{bal} б.</b>",
            parse_mode="HTML",
        )
        return

    pov_note = f" (включая +{poverty} б. пособия малоимущим)" if poverty > 0 else ""
    await message.reply(
        f"🎁 <b>ЕЖЕДНЕВНЫЙ БОНУС ПОЛУЧЕН!</b>\n"
        f"💵 Начислено: <b>+{reward} б.</b>{pov_note}\n"
        f"🔥 Стрик подряд: <b>{streak} дн.</b>\n"
        f"💰 Новый баланс: <b>{bal} б.</b>",
        parse_mode="HTML",
    )


@router.message(Command("баланс", "бабки", "wallet"))
async def cmd_balance(message: Message, db: Database) -> None:
    if not message.from_user:
        return
    chat_id = message.chat.id
    user = message.from_user
    await db.upsert_user(chat_id, user.id, user.username or "", user.full_name)
    prof = await db.get_user_profile(chat_id, user.id)
    bal = prof.points if prof else 0
    can_claim, left, streak = await db.get_daily_status(chat_id, user.id)
    daily_line = (
        "🎁 Ежедневный бонус: <b>готов к получению!</b>"
        if can_claim
        else f"⏳ До следующего бонуса: <b>{_fmt_wait_left(left)}</b>"
    )
    kb = None
    if can_claim:
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="🎁 Забрать ежедневный бонус",
                        callback_data=f"daily:claim:{user.id}",
                    )
                ]
            ]
        )
    earned_today = await db.get_daily_chat_earned(chat_id, user.id)
    perks = await db.list_active_perks(chat_id, user.id)
    daily_cap = 240 if perks.get("points_magnet", 0) > 0 else 120
    vip_badge = " 👑 <b>Теневой Магнат</b>" if perks.get("vip_status", 0) > 0 else ""
    rank = _wealth_rank(bal)
    await message.reply(
        f"💰 <b>КОШЕЛЁК: {html.escape(_display_name(user.username, user.full_name))}</b>{vip_badge}\n"
        f"🏅 Статус: <b>{rank}</b>\n"
        f"💵 Баланс: <b>{bal} б.</b>\n"
        f"💬 За чат сегодня: <b>{earned_today}/{daily_cap} б.</b>\n"
        f"🔥 Стрик бонусов: <b>{streak} дн.</b>\n"
        f"{daily_line}",
        parse_mode="HTML",
        reply_markup=kb,
    )


@router.message(Command("выписка", "ledger", "транзакции", "история_балла"))
async def cmd_economy_ledger(message: Message, db: Database) -> None:
    if not message.from_user:
        return
    chat_id = message.chat.id
    user = message.from_user
    await db.upsert_user(chat_id, user.id, user.username or "", user.full_name)
    rows = await db.get_economy_log(chat_id, user.id, limit=15)
    if not rows:
        await message.reply("🧾 Выписка пока пуста — операций с баллами ещё не было.")
        return
    from datetime import datetime, timedelta, timezone

    lines: list[str] = []
    for r in rows:
        dt = datetime.fromtimestamp(float(r["created_at"]), tz=timezone.utc) + timedelta(hours=3)
        d = int(r["delta"])
        sign = f"+{d}" if d > 0 else str(d)
        icon = "🟢" if d > 0 else "🔴"
        lines.append(
            f"{icon} <code>{dt.strftime('%d.%m %H:%M')}</code> | <b>{sign} б.</b> "
            f"→ {r['balance_after']} | {html.escape(str(r['reason']))}"
        )
    name = _display_name(user.username, user.full_name)
    await message.reply(
        f"🧾 <b>ВЫПИСКА ПО СЧЁТУ: {html.escape(name)}</b>\n\n" + "\n".join(lines),
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("daily:claim:"))
async def cb_daily_claim(callback: CallbackQuery, db: Database) -> None:
    if not callback.data or not callback.from_user or not callback.message:
        return
    owner_id = int(callback.data.split(":", 2)[2])
    if callback.from_user.id != owner_id:
        await callback.answer("Это не твой кошелёк! Напиши /бонус себе.", show_alert=True)
        return
    chat_id = callback.message.chat.id
    await db.upsert_user(
        chat_id,
        callback.from_user.id,
        callback.from_user.username or "",
        callback.from_user.full_name,
    )
    claimed, left, reward, streak, bal, poverty = await db.claim_daily_bonus(
        chat_id, callback.from_user.id
    )
    if not claimed:
        await callback.answer(f"Бонус уже забран! Жди {_fmt_wait_left(left)}.", show_alert=True)
        return
    pov_note = f" (+{poverty} пособие)" if poverty > 0 else ""
    await callback.answer(f"+{reward} б.{pov_note}! Баланс: {bal} б.")
    try:
        await callback.message.edit_text(
            f"💰 <b>КОШЕЛЁК: {html.escape(_display_name(callback.from_user.username, callback.from_user.full_name))}</b>\n"
            f"🎁 Бонус забран: <b>+{reward} б.</b>{pov_note}\n"
            f"🔥 Стрик: <b>{streak} дн.</b> | 💵 Баланс: <b>{bal} б.</b>",
            parse_mode="HTML",
            reply_markup=None,
        )
    except Exception:
        pass


@router.message(Command("паспорт", "passport"))
async def cmd_passport(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    target = await _resolve_target(message, bot, db)
    if target:
        t_id, name = target
    elif message.from_user:
        t_id = message.from_user.id
        u = message.from_user
        await db.upsert_user(chat_id, u.id, u.username or "", u.full_name)
        name = _display_name(u.username, u.full_name)
    else:
        return

    prof = await db.get_user_profile(chat_id, t_id)
    if not prof:
        await message.reply("🤷‍♂️ Не нашёл этого гражданина в базе чата.")
        return

    saved_quotes = await db.get_user_saved_quote_texts(chat_id, t_id, limit=5)
    recent_user_msgs = await db.get_user_message_archive(chat_id, t_id, limit=25)
    old_quotes = await db.get_user_old_quotes(chat_id, t_id, limit=5)
    all_quotes = list(dict.fromkeys([*saved_quotes, *recent_user_msgs, *old_quotes]))
    top_quote = all_quotes[0] if all_quotes else "Пока ничем не спалился"

    traits = await brain.generate_passport_traits(name, all_quotes)
    ava = await _fetch_avatar_bytes(bot, t_id)
    doc_num = f"{abs(chat_id) % 10000:04d}-{t_id % 100000:05d}"
    card = generate_passport_card(
        avatar_bytes=ava,
        display_name=name,
        doc_number=doc_num,
        title=prof.title or "",
        points=prof.points,
        convictions=prof.convictions,
        bs_caught=prof.bs_caught,
        traits=traits,
        quote=top_quote,
    )
    await message.answer_photo(
        photo=BufferedInputFile(card, filename="passport.png"),
        caption=f"🪪 <b>Паспорт гражданина {html.escape(name)}</b>",
        parse_mode="HTML",
        reply_to_message_id=(
            message.reply_to_message.message_id
            if message.reply_to_message
            else message.message_id
        ),
    )


def _format_bet_text(
    bet: dict[str, object], wagers: list[dict[str, object]]
) -> str:
    yes_sum = sum(int(w["amount"]) for w in wagers if w["side"] == "yes")
    no_sum = sum(int(w["amount"]) for w in wagers if w["side"] == "no")
    yes_cnt = sum(1 for w in wagers if w["side"] == "yes")
    no_cnt = sum(1 for w in wagers if w["side"] == "no")
    total = yes_sum + no_sum
    return (
        f"📈 <b>ТОТАЛИЗАТОР ЧАТА #{int(bet['bet_id']):03d}</b>\n"
        f"📌 <b>Событие:</b> {html.escape(str(bet['topic']))}\n"
        f"👤 <b>Открыл:</b> {html.escape(str(bet['creator_name']))}\n\n"
        f"✅ <b>ДА:</b> {yes_sum} б. ({yes_cnt} чел.)\n"
        f"❌ <b>НЕТ:</b> {no_sum} б. ({no_cnt} чел.)\n"
        f"💰 <b>Общий банк:</b> {total} б.\n\n"
        f"<i>Делай ставку кнопками ниже. Итог закрывает автор спора или админ.</i>"
    )


def _bet_keyboard(bet_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ ДА 10 б.", callback_data=f"bet:wager:{bet_id}:yes:10"),
                InlineKeyboardButton(text="✅ ДА 25 б.", callback_data=f"bet:wager:{bet_id}:yes:25"),
                InlineKeyboardButton(text="✅ ДА 50 б.", callback_data=f"bet:wager:{bet_id}:yes:50"),
            ],
            [
                InlineKeyboardButton(text="❌ НЕТ 10 б.", callback_data=f"bet:wager:{bet_id}:no:10"),
                InlineKeyboardButton(text="❌ НЕТ 25 б.", callback_data=f"bet:wager:{bet_id}:no:25"),
                InlineKeyboardButton(text="❌ НЕТ 50 б.", callback_data=f"bet:wager:{bet_id}:no:50"),
            ],
            [
                InlineKeyboardButton(text="🏆 Выиграло ДА", callback_data=f"bet:win:{bet_id}:yes"),
                InlineKeyboardButton(text="🏆 Выиграло НЕТ", callback_data=f"bet:win:{bet_id}:no"),
                InlineKeyboardButton(text="🚫 Отмена", callback_data=f"bet:cancel:{bet_id}"),
            ],
        ]
    )


@router.message(Command("ставка", "спор", "bet"))
async def cmd_bet(message: Message, bot: Bot, db: Database) -> None:
    if not await _require_admin(message, bot):
        return
    if not message.from_user:
        return
    parts = (message.text or "").split(maxsplit=1)
    topic = parts[1].strip() if len(parts) > 1 else ""
    if not topic:
        await message.reply(
            "📈 Укажи тему спора! Пример:\n<code>/ставка Саня сегодня опоздает на пиво?</code>",
            parse_mode="HTML",
        )
        return

    chat_id = message.chat.id
    user = message.from_user
    creator_name = _display_name(user.username, user.full_name)
    await db.upsert_user(chat_id, user.id, user.username or "", user.full_name)
    bet_id = await db.create_bet(chat_id, user.id, creator_name, topic)
    bet = await db.get_bet(bet_id)
    if not bet:
        return

    sent = await message.reply(
        _format_bet_text(bet, []),
        parse_mode="HTML",
        reply_markup=_bet_keyboard(bet_id),
    )
    await db.set_bet_message_id(bet_id, sent.message_id)


@router.callback_query(F.data.startswith("bet:"))
async def cb_bet(callback: CallbackQuery, bot: Bot, db: Database) -> None:
    if not callback.data or not callback.from_user or not callback.message:
        return
    parts = callback.data.split(":")
    action = parts[1]
    bet_id = int(parts[2])
    bet = await db.get_bet(bet_id)
    if not bet or bet["status"] != "open":
        await callback.answer("Эта ставка уже закрыта!", show_alert=True)
        return

    chat_id = int(bet["chat_id"])
    user = callback.from_user
    user_name = _display_name(user.username, user.full_name)
    await db.upsert_user(chat_id, user.id, user.username or "", user.full_name)

    if action == "wager" and len(parts) == 5:
        side = parts[3]
        amount = int(parts[4])
        prof = await db.get_user_profile(chat_id, user.id)
        if not prof or prof.points < amount:
            have = prof.points if prof else 0
            await callback.answer(
                f"Не хватает баллов! Нужно {amount} б., у тебя {have}. Забери /бонус!",
                show_alert=True,
            )
            return

        ok, err = await db.place_bet_wager(bet_id, user.id, user_name, side, amount)
        if not ok:
            await callback.answer(err, show_alert=True)
            return

        await db.adjust_points(chat_id, user.id, -amount)
        wagers = await db.get_bet_wagers(bet_id)
        try:
            await callback.message.edit_text(
                _format_bet_text(bet, wagers),
                parse_mode="HTML",
                reply_markup=_bet_keyboard(bet_id),
            )
        except Exception:
            pass
        side_lbl = "ДА" if side == "yes" else "НЕТ"
        await callback.answer(f"Ставка {amount} б. на «{side_lbl}» принята!")
        return

    # Only creator, chat admin, or bot root can close/cancel a bet.
    is_allowed = is_root_user(user) or user.id == int(bet["creator_id"])
    if not is_allowed and callback.message.chat.type in ("group", "supergroup"):
        try:
            m = await bot.get_chat_member(chat_id, user.id)
            is_allowed = m.status in ("creator", "administrator")
        except Exception:
            is_allowed = False
    if not is_allowed:
        await callback.answer("Закрыть ставку может только её автор или админ чата!", show_alert=True)
        return

    wagers = await db.get_bet_wagers(bet_id)
    if action == "cancel":
        await db.close_bet(bet_id, "cancelled")
        for w in wagers:
            await db.adjust_points(chat_id, int(w["user_id"]), int(w["amount"]))
        await callback.answer("Ставка отменена, баллы возвращены.")
        await callback.message.edit_text(
            f"🚫 <b>ТОТАЛИЗАТОР #{bet_id:03d} ОТМЕНЁН</b>\n"
            f"📌 {html.escape(str(bet['topic']))}\n"
            f"💸 Все ставки возвращены участникам.",
            parse_mode="HTML",
            reply_markup=None,
        )
        return

    if action == "win" and len(parts) == 4:
        win_side = parts[3]
        await db.close_bet(bet_id, f"won_{win_side}")
        winners = [w for w in wagers if w["side"] == win_side]
        losers = [w for w in wagers if w["side"] != win_side]
        total_bank = sum(int(w["amount"]) for w in wagers)
        win_pool = sum(int(w["amount"]) for w in winners)
        win_lbl = "✅ ДА" if win_side == "yes" else "❌ НЕТ"

        if not winners or not losers:
            # No opposite bets -> refund everyone.
            for w in wagers:
                await db.adjust_points(chat_id, int(w["user_id"]), int(w["amount"]))
            await callback.answer("Не было ставок с двух сторон — всем возврат.")
            await callback.message.edit_text(
                f"📈 <b>ТОТАЛИЗАТОР #{bet_id:03d} ЗАКРЫТ ({win_lbl})</b>\n"
                f"📌 {html.escape(str(bet['topic']))}\n\n"
                f"🤷‍♂️ Не было ставок на обе стороны — всем вернули их баллы.",
                parse_mode="HTML",
                reply_markup=None,
            )
            return

        payout_lines: list[str] = []
        distributed = 0
        # Sort winners descending by wager so rounding remainder goes fairly to largest bettors.
        winners_sorted = sorted(winners, key=lambda x: int(x["amount"]), reverse=True)
        for idx, w in enumerate(winners_sorted):
            stake = int(w["amount"])
            if idx == len(winners_sorted) - 1:
                payout = max(stake, total_bank - distributed)
            else:
                payout = (total_bank * stake) // win_pool
                distributed += payout
            await db.adjust_points(chat_id, int(w["user_id"]), payout)
            payout_lines.append(
                f"• {html.escape(str(w['user_name']))}: поставил {stake} б. → получил <b>{payout} б.</b>"
            )

        await callback.answer(f"Победила сторона «{win_lbl}»!")
        await callback.message.edit_text(
            f"🏆 <b>ТОТАЛИЗАТОР #{bet_id:03d} ЗАКРЫТ!</b>\n"
            f"📌 <b>Событие:</b> {html.escape(str(bet['topic']))}\n"
            f"🎯 <b>Сыграло:</b> {win_lbl} | 💰 <b>Банк:</b> {total_bank} б.\n\n"
            + "\n".join(payout_lines),
            parse_mode="HTML",
            reply_markup=None,
        )


_RAID_SEQ = 0
_ACTIVE_RAIDS: dict[int, dict[str, object]] = {}
_RAID_CHAT_LAST: dict[int, float] = {}
RAID_ENTRY_COST = 15
RAID_COOLDOWN_SEC = 300


async def _start_raid_flow(
    message: Message, bot: Bot, db: Database, initiator_id: int, initiator_name: str
) -> None:
    global _RAID_SEQ
    chat_id = message.chat.id
    now = time.monotonic()
    last = _RAID_CHAT_LAST.get(chat_id, 0.0)
    if now - last < RAID_COOLDOWN_SEC:
        left = int(RAID_COOLDOWN_SEC - (now - last))
        await message.reply(f"🚨 Менты ещё пасут общак! Следующий рейд через {left} сек.")
        return

    treasury = await db.get_treasury(chat_id)
    if treasury < 100:
        await message.reply(
            f"🏦 В общаке всего <b>{treasury} б.</b> — на дело идти не с чем (минимум 100 б. для рейда).",
            parse_mode="HTML",
        )
        return

    prof = await db.get_user_profile(chat_id, initiator_id)
    if not prof or prof.points < RAID_ENTRY_COST:
        have = prof.points if prof else 0
        await message.reply(f"💸 Вход в рейд стоит {RAID_ENTRY_COST} б., у тебя {have}.")
        return

    await db.adjust_points(chat_id, initiator_id, -RAID_ENTRY_COST)
    await db.adjust_treasury(chat_id, RAID_ENTRY_COST)
    _RAID_CHAT_LAST[chat_id] = now

    _RAID_SEQ += 1
    raid_id = _RAID_SEQ
    raid = {
        "raid_id": raid_id,
        "chat_id": chat_id,
        "members": {initiator_id: initiator_name},
        "message_id": None,
        "open": True,
    }
    _ACTIVE_RAIDS[raid_id] = raid

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"🏴‍☠️ Вписаться в рейд (-{RAID_ENTRY_COST} б.)",
                    callback_data=f"raid:join:{raid_id}",
                )
            ]
        ]
    )
    new_treasury = await db.get_treasury(chat_id)
    sent = await message.reply(
        f"🏴‍☠️ <b>СБОР НА РЕЙД ОБЩАКА!</b>\n"
        f"🏦 В казне: <b>{new_treasury} б.</b> | Вход: <b>{RAID_ENTRY_COST} б.</b>\n"
        f"👥 В деле (1/3 мин.): {html.escape(initiator_name)}\n\n"
        f"⏳ <i>Сбор банды 30 секунд — нужно минимум 3 человека!</i>",
        parse_mode="HTML",
        reply_markup=kb,
    )
    raid["message_id"] = sent.message_id
    asyncio.create_task(_finalize_raid_after_delay(bot, db, raid_id))


async def _finalize_raid_after_delay(bot: Bot, db: Database, raid_id: int) -> None:
    await asyncio.sleep(30)
    raid = _ACTIVE_RAIDS.pop(raid_id, None)
    if not raid or not raid.get("open"):
        return
    raid["open"] = False
    chat_id = int(raid["chat_id"])  # type: ignore[arg-type]
    msg_id = raid.get("message_id")
    members: dict[int, str] = raid["members"]  # type: ignore[assignment]

    if len(members) < 3:
        for uid in members:
            await db.adjust_points(chat_id, uid, RAID_ENTRY_COST)
            await db.adjust_treasury(chat_id, -RAID_ENTRY_COST)
        text = (
            f"🐔 <b>РЕЙД СОРВАЛСЯ!</b>\n"
            f"Набралось только {len(members)}/3 чел. — зассали идти на дело. Взносы возвращены."
        )
    else:
        treasury = await db.get_treasury(chat_id)
        names = ", ".join(html.escape(n) for n in members.values())
        if random.random() < 0.55 and treasury >= 50:
            loot_total = int(treasury * random.uniform(0.45, 0.70))
            share = max(1, loot_total // len(members))
            actual_taken = share * len(members)
            left_treasury = await db.adjust_treasury(chat_id, -actual_taken)
            for uid in members:
                await db.adjust_points(chat_id, uid, share, reason="Рейд: доля общака")
            text = (
                f"💰 <b>ОБЩАК ВЗЯТ!</b>\n"
                f"Банда ({names}) вынесла <b>{actual_taken} б.</b> — по <b>+{share} б.</b> каждому!\n"
                f"🏦 В казне осталось: {left_treasury} б."
            )
        else:
            for uid in members:
                await db.set_curse(chat_id, uid, "parrot", 3)
            text = (
                f"🚨 <b>ОБЛАВА НА РЕЙДЕ!</b>\n"
                f"Вся банда ({names}) повязана мусорами и отправлена в режим клоуна на 3 мин.!\n"
                f"🏦 Взносы остались в общаке ({treasury} б.)."
            )

    if msg_id:
        try:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=int(msg_id),
                text=text,
                parse_mode="HTML",
                reply_markup=None,
            )
            return
        except Exception:
            pass
    await bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML")


def _treasury_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="💸 Вкинуть 10 б.", callback_data="treasury:donate:10"),
                InlineKeyboardButton(text="💸 Вкинуть 25 б.", callback_data="treasury:donate:25"),
                InlineKeyboardButton(text="💸 Вкинуть 50 б.", callback_data="treasury:donate:50"),
            ],
            [
                InlineKeyboardButton(
                    text=f"🏴‍☠️ Объявить рейд ({RAID_ENTRY_COST} б.)",
                    callback_data="raid:start",
                )
            ],
        ]
    )


def _treasury_text(treasury: int, note: str = "") -> str:
    extra = f"\n\n{note}" if note else ""
    return (
        f"🏦 <b>ОБЩАК ЧАТА: {treasury} б.</b>\n"
        f"💸 Сюда капают штрафы из /штраф, проигрыши в /рулетка, а также взятки, бусты и УДО из /суд.\n"
        f"💵 Вкинуть бабок: <code>/общак [сумма]</code> или кнопками ниже.\n"
        f"🏴‍☠️ Собери 3+ кентов через <code>/рейд</code>, чтобы попробовать его обнести!{extra}"
    )


@router.message(Command("общак", "казна", "treasury"))
async def cmd_treasury(message: Message, db: Database) -> None:
    if not message.from_user:
        return
    chat_id = message.chat.id
    user = message.from_user
    args = (message.text or "").split()[1:]

    if args and args[0].isdigit():
        amount = int(args[0])
        if amount <= 0 or amount > 10000:
            await message.reply("💸 Укажи нормальную сумму от 1 до 10000 б.")
            return
        await db.upsert_user(chat_id, user.id, user.username or "", user.full_name)
        prof = await db.get_user_profile(chat_id, user.id)
        if not prof or prof.points < amount:
            have = prof.points if prof else 0
            await message.reply(f"💸 Не хватает баллов! Нужно {amount} б., у тебя {have}.")
            return
        new_bal = await db.adjust_points(chat_id, user.id, -amount)
        treasury = await db.adjust_treasury(chat_id, amount)
        u_name = _display_name(user.username, user.full_name)
        await message.reply(
            f"🏦 {html.escape(u_name)} вкинул в общак <b>{amount} б.</b>!\n"
            f"💰 В казне теперь: <b>{treasury} б.</b> | Твой баланс: {new_bal} б.",
            parse_mode="HTML",
        )
        return

    treasury = await db.get_treasury(chat_id)
    await message.reply(
        _treasury_text(treasury),
        parse_mode="HTML",
        reply_markup=_treasury_kb(),
    )


@router.callback_query(F.data.startswith("treasury:donate:"))
async def cb_treasury_donate(callback: CallbackQuery, db: Database) -> None:
    if not callback.data or not callback.from_user or not callback.message:
        return
    amount = int(callback.data.split(":", 2)[2])
    chat_id = callback.message.chat.id
    u = callback.from_user
    await db.upsert_user(chat_id, u.id, u.username or "", u.full_name)
    prof = await db.get_user_profile(chat_id, u.id)
    if not prof or prof.points < amount:
        have = prof.points if prof else 0
        await callback.answer(f"Не хватает баллов! Нужно {amount} б., у тебя {have}.", show_alert=True)
        return

    new_bal = await db.adjust_points(chat_id, u.id, -amount)
    treasury = await db.adjust_treasury(chat_id, amount)
    u_name = _display_name(u.username, u.full_name)
    try:
        await callback.message.edit_text(
            _treasury_text(
                treasury,
                note=f"🤝 <i>{html.escape(u_name)} вкинул +{amount} б. в общак!</i>",
            ),
            parse_mode="HTML",
            reply_markup=_treasury_kb(),
        )
    except Exception:
        pass
    await callback.answer(f"Вкинул {amount} б. в общак! (твой баланс: {new_bal} б.)")


@router.message(Command("рейд", "raid"))
async def cmd_raid(message: Message, bot: Bot, db: Database) -> None:
    if not message.from_user:
        return
    u = message.from_user
    await db.upsert_user(message.chat.id, u.id, u.username or "", u.full_name)
    await _start_raid_flow(message, bot, db, u.id, _display_name(u.username, u.full_name))


@router.callback_query(F.data.startswith("raid:"))
async def cb_raid(callback: CallbackQuery, bot: Bot, db: Database) -> None:
    if not callback.data or not callback.from_user or not callback.message:
        return
    parts = callback.data.split(":")
    u = callback.from_user
    chat_id = callback.message.chat.id
    await db.upsert_user(chat_id, u.id, u.username or "", u.full_name)
    u_name = _display_name(u.username, u.full_name)

    if parts[1] == "start":
        await callback.answer()
        await _start_raid_flow(callback.message, bot, db, u.id, u_name)
        return

    if parts[1] == "join" and len(parts) == 3:
        raid_id = int(parts[2])
        raid = _ACTIVE_RAIDS.get(raid_id)
        if not raid or not raid.get("open"):
            await callback.answer("Сбор на этот рейд уже закрыт!", show_alert=True)
            return
        members: dict[int, str] = raid["members"]  # type: ignore[assignment]
        if u.id in members:
            await callback.answer("Ты уже в банде!", show_alert=True)
            return

        prof = await db.get_user_profile(chat_id, u.id)
        if not prof or prof.points < RAID_ENTRY_COST:
            have = prof.points if prof else 0
            await callback.answer(f"Нужно {RAID_ENTRY_COST} б. для входа, у тебя {have}.", show_alert=True)
            return

        await db.adjust_points(chat_id, u.id, -RAID_ENTRY_COST)
        new_treasury = await db.adjust_treasury(chat_id, RAID_ENTRY_COST)
        members[u.id] = u_name
        names = ", ".join(html.escape(n) for n in members.values())
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=f"🏴‍☠️ Вписаться в рейд (-{RAID_ENTRY_COST} б.)",
                        callback_data=f"raid:join:{raid_id}",
                    )
                ]
            ]
        )
        try:
            await callback.message.edit_text(
                f"🏴‍☠️ <b>СБОР НА РЕЙД ОБЩАКА!</b>\n"
                f"🏦 В казне: <b>{new_treasury} б.</b> | Вход: <b>{RAID_ENTRY_COST} б.</b>\n"
                f"👥 В деле ({len(members)}/3 мин.): {names}\n\n"
                f"⏳ <i>Сбор банды 30 секунд — нужно минимум 3 человека!</i>",
                parse_mode="HTML",
                reply_markup=kb,
            )
        except Exception:
            pass
        await callback.answer(f"Ты в деле! (-{RAID_ENTRY_COST} б.)")


@router.message(Command("фанфик", "fanfic", "ситком"))
async def cmd_fanfic(
    message: Message, db: Database, brain: TribunalBrain
) -> None:
    context = await db.get_recent_context(message.chat.id, limit=30)
    if len(context) < 4:
        await message.reply("🎬 В чате пока маловато сообщений для сценария — пообщайтесь чуть-чуть!")
        return
    story = await brain.generate_fanfic(context)
    await message.reply(
        f"🎬 <b>ФАНФИК ПО МОТИВАМ ЧАТА</b>\n\n{html.escape(story)}",
        parse_mode="HTML",
    )


@router.message(Command("вброс", "срачтема", "vbros", "bait"))
async def cmd_bait(
    message: Message, db: Database, brain: TribunalBrain
) -> None:
    context = await db.get_recent_context(message.chat.id, limit=25)
    bait = await brain.generate_provocation(context)
    await message.reply(
        f"🔥 <b>ВБРОС ДЛЯ СРАЧА:</b>\n\n{html.escape(bait)}",
        parse_mode="HTML",
    )


@dataclass
class InterrogationSession:
    chat_id: int
    target_id: int
    target_name: str
    questions: list[str]
    answers: list[str] = field(default_factory=list)
    step: int = 0
    aborted: bool = False
    event: asyncio.Event = field(default_factory=asyncio.Event)


_ACTIVE_INTERROGATIONS: dict[tuple[int, int], InterrogationSession] = {}


def capture_interrogation_answer(chat_id: int, user_id: int, text: str) -> bool:
    """Capture a chat reply if `user_id` is currently under interrogation."""
    sess = _ACTIVE_INTERROGATIONS.get((chat_id, user_id))
    if not sess or sess.aborted:
        return False
    if len(sess.answers) == sess.step:
        sess.answers.append(text[:300])
        sess.event.set()
        return True
    return False


async def _run_interrogation_flow(
    anchor: Message,
    bot: Bot,
    db: Database,
    brain: TribunalBrain,
    sess: InterrogationSession,
) -> None:
    key = (sess.chat_id, sess.target_id)
    try:
        for idx, question in enumerate(sess.questions):
            if sess.aborted:
                return
            sess.step = idx
            sess.event.clear()
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text="🐔 Слиться с допроса",
                            callback_data=f"interr:abort:{sess.target_id}",
                        )
                    ]
                ]
            )
            await bot.send_message(
                chat_id=sess.chat_id,
                text=(
                    f"🕵️ <b>ДОПРОС {html.escape(sess.target_name)} — ВОПРОС {idx + 1}/3</b>\n\n"
                    f"❓ <i>{html.escape(question)}</i>\n\n"
                    f"⏳ <i>Ответь обычным сообщением в чат (40 сек.)</i>"
                ),
                parse_mode="HTML",
                reply_markup=kb,
            )
            try:
                await asyncio.wait_for(sess.event.wait(), timeout=40)
            except asyncio.TimeoutError:
                if len(sess.answers) == idx:
                    sess.answers.append("[промолчал как партизан]")

            if sess.aborted:
                return

        qa_pairs = list(zip(sess.questions, sess.answers))
        answered_cnt = sum(1 for a in sess.answers if a != "[промолчал как партизан]")
        verdict = await brain.generate_interrogation_verdict(sess.target_name, qa_pairs)

        bonus_note = ""
        if answered_cnt >= 2:
            await db.adjust_points(sess.chat_id, sess.target_id, 15)
            bonus_note = "\n\n💰 <b>+15 б.</b> за честные (почти) показания!"

        await bot.send_message(
            chat_id=sess.chat_id,
            text=(
                f"📋 <b>ПРОТОКОЛ ДОПРОСА // {html.escape(sess.target_name)}</b>\n\n"
                f"{html.escape(verdict)}{bonus_note}"
            ),
            parse_mode="HTML",
            reply_to_message_id=anchor.message_id,
        )
    finally:
        _ACTIVE_INTERROGATIONS.pop(key, None)


@router.message(Command("допрос", "интервью", "interrogation"))
async def cmd_interrogation(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not message.from_user:
        return
    chat_id = message.chat.id
    me = await bot.get_me()
    target = await _resolve_target(message, bot, db)
    if target:
        t_id, t_name = target
    else:
        t_id = message.from_user.id
        await db.upsert_user(
            chat_id, t_id, message.from_user.username or "", message.from_user.full_name
        )
        t_name = _display_name(message.from_user.username, message.from_user.full_name)

    if t_id == me.id:
        await message.reply("🕵️ Следователь сам себя не допрашивает, умник.")
        return

    key = (chat_id, t_id)
    if key in _ACTIVE_INTERROGATIONS:
        await message.reply(f"🕵️ {html.escape(t_name)} уже сидит на допросе — подожди окончания!", parse_mode="HTML")
        return

    quotes = await db.get_user_old_quotes(chat_id, t_id, limit=10)
    context = await db.get_user_context(chat_id, t_id, limit=15)
    questions = await brain.generate_interrogation_questions(t_name, quotes, context)

    sess = InterrogationSession(
        chat_id=chat_id,
        target_id=t_id,
        target_name=t_name,
        questions=questions,
    )
    _ACTIVE_INTERROGATIONS[key] = sess
    asyncio.create_task(_run_interrogation_flow(message, bot, db, brain, sess))


@router.callback_query(F.data.startswith("interr:abort:"))
async def cb_interrogation_abort(callback: CallbackQuery) -> None:
    if not callback.data or not callback.from_user or not callback.message:
        return
    target_id = int(callback.data.split(":", 2)[2])
    chat_id = callback.message.chat.id
    sess = _ACTIVE_INTERROGATIONS.get((chat_id, target_id))
    if not sess:
        await callback.answer("Допрос уже завершён!", show_alert=True)
        return
    if callback.from_user.id != target_id:
        await callback.answer("Слиться с допроса может только сам допрашиваемый!", show_alert=True)
        return
    sess.aborted = True
    sess.event.set()
    await callback.answer("Слился!")
    try:
        await callback.message.edit_text(
            f"🐔 <b>{html.escape(sess.target_name)} официально слился с допроса</b> и убежал в закат!",
            parse_mode="HTML",
            reply_markup=None,
        )
    except Exception:
        pass


@router.message(Command("заказ", "охота", "bounty"))
async def cmd_bounty(message: Message, bot: Bot, db: Database) -> None:
    if not await _require_admin(message, bot):
        return
    if not message.from_user:
        return
    chat_id = message.chat.id
    args = (message.text or "").split()[1:]

    target = await _resolve_target(message, bot, db)
    if not target:
        open_list = await db.get_open_bounties(chat_id)
        if not open_list:
            await message.reply(
                "🎯 Активных заказов нет.\n"
                "Чтобы повесить награду из общака: <code>/заказ @user 50</code> (или реплаем <code>/заказ 50</code>).",
                parse_mode="HTML",
            )
            return
        lines = ["🎯 <b>АКТИВНЫЕ ЗАКАЗЫ НА ГОЛОВЫ:</b>\n"]
        for b in open_list:
            lines.append(f"• {html.escape(str(b['target_name']))} — <b>{b['reward']} б.</b>")
        lines.append("\n<i>Выполнение: победить в /дуэль, обнести в /ограбить или засудить в /суд.</i>")
        await message.reply("\n".join(lines), parse_mode="HTML")
        return

    t_id, t_name = target
    me = await bot.get_me()
    if t_id == me.id:
        await message.reply("🎯 На судью заказ не вешают!")
        return

    existing = await db.get_open_bounty_for_target(chat_id, t_id)
    if existing:
        await message.reply(
            f"🎯 На {html.escape(t_name)} уже висит активный заказ на <b>{existing['reward']} б.</b>!",
            parse_mode="HTML",
        )
        return

    reward = 50
    for a in args:
        if a.isdigit():
            reward = max(20, min(500, int(a)))
            break

    treasury = await db.get_treasury(chat_id)
    if treasury < reward:
        await message.reply(
            f"🏦 В общаке только <b>{treasury} б.</b>, а заказ стоит {reward} б. Вкиньте в /общак!",
            parse_mode="HTML",
        )
        return

    await db.adjust_treasury(chat_id, -reward)
    await db.create_bounty(chat_id, t_id, t_name, reward, message.from_user.id)
    await message.reply(
        f"🎯 <b>ОТКРЫТ ЗАКАЗ НА ГОЛОВУ {html.escape(t_name)}!</b>\n"
        f"💰 <b>Награда из общака:</b> {reward} б.\n"
        f"🗡 <i>Кто первый победит цель в /дуэль, обнесёт в /ограбить или засудит в /суд — забирает весь куш!</i>",
        parse_mode="HTML",
    )
