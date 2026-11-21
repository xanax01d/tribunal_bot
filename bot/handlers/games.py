"""Interactive group games: /дилемма, /барабан, /лутбокс."""

from __future__ import annotations

import asyncio
import html
import random
from dataclasses import dataclass, field
from typing import Optional

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bot.config import is_root_user
from bot.db import Database
from bot.handlers.court import grant_court_immunity
from bot.llm import TribunalBrain

router = Router(name="games")


def _display_name(username: Optional[str], full_name: Optional[str]) -> str:
    if username:
        return f"@{username}"
    return full_name or "Безымянный"


async def _is_admin(message: Message, bot: Bot) -> bool:
    if not message.from_user:
        return False
    if is_root_user(message.from_user):
        return True
    if message.chat.type not in ("group", "supergroup"):
        return True
    member = await bot.get_chat_member(message.chat.id, message.from_user.id)
    return member.status in ("administrator", "creator")


# ---------------------------------------------------------------------------
# 1. /дилемма (Prisoner's Dilemma)
# ---------------------------------------------------------------------------

@dataclass
class DilemmaGame:
    game_id: int
    chat_id: int
    p1_id: int
    p1_name: str
    p2_id: Optional[int] = None
    p2_name: str = ""
    choices: dict[int, str] = field(default_factory=dict)  # user_id -> 'split' | 'steal'
    message_id: Optional[int] = None
    closed: bool = False


_DILEMMA_SEQ = 0
_DILEMMAS: dict[int, DilemmaGame] = {}


def _dilemma_kb(game: DilemmaGame) -> InlineKeyboardMarkup:
    if game.p2_id is None:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="🤝 Войти в игру (банк 40 б.)",
                        callback_data=f"dil:join:{game.game_id}",
                    )
                ]
            ]
        )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🤝 Поделить",
                    callback_data=f"dil:pick:{game.game_id}:split",
                ),
                InlineKeyboardButton(
                    text="🐀 Крысануть",
                    callback_data=f"dil:pick:{game.game_id}:steal",
                ),
            ]
        ]
    )


async def _resolve_dilemma(bot: Bot, db: Database, game: DilemmaGame) -> None:
    if game.closed:
        return
    game.closed = True
    _DILEMMAS.pop(game.game_id, None)

    if game.p2_id is None:
        text = f"🐀 <b>ДИЛЕММА ОТМЕНЕНА</b>\nНикто не рискнул сесть за один стол с {html.escape(game.p1_name)}."
    elif len(game.choices) < 2:
        text = "⏳ <b>ДИЛЕММА ЗАКРЫТА</b>\nКто-то зассал и не нажал кнопку вовремя. Банк сгорел."
    else:
        c1 = game.choices[game.p1_id]
        c2 = game.choices[game.p2_id]
        n1 = html.escape(game.p1_name)
        n2 = html.escape(game.p2_name)

        if c1 == "split" and c2 == "split":
            await db.adjust_points(game.chat_id, game.p1_id, 20)
            await db.adjust_points(game.chat_id, game.p2_id, 20)
            text = (
                f"🤝 <b>МИР И ДРУЖБА!</b>\n"
                f"{n1} и {n2} оба выбрали <b>Поделить</b> — каждому по <b>+20 б.</b>!"
            )
        elif c1 == "steal" and c2 == "split":
            await db.adjust_points(game.chat_id, game.p1_id, 40)
            text = (
                f"🐀 <b>КРЫСА ПОБЕДИЛА!</b>\n"
                f"{n1} выбрал <b>Крысануть</b> и забрал все <b>+40 б.</b>, а {n2} поверил людям и ушёл с нулём!"
            )
        elif c1 == "split" and c2 == "steal":
            await db.adjust_points(game.chat_id, game.p2_id, 40)
            text = (
                f"🐀 <b>КРЫСА ПОБЕДИЛА!</b>\n"
                f"{n2} выбрал <b>Крысануть</b> и забрал все <b>+40 б.</b>, а {n1} поверил людям и ушёл с нулём!"
            )
        else:
            text = (
                f"💩 <b>ДВЕ КРЫСЫ В ОДНОЙ БАНКЕ!</b>\n"
                f"И {n1}, и {n2} нажали <b>Крысануть</b> — оба получают <b>0 б.</b> и звание главных крыс чата!"
            )

    if game.message_id:
        try:
            await bot.edit_message_text(
                chat_id=game.chat_id,
                message_id=game.message_id,
                text=text,
                parse_mode="HTML",
            )
            return
        except Exception:
            pass
    await bot.send_message(game.chat_id, text, parse_mode="HTML")


async def _expire_dilemma(bot: Bot, db: Database, game_id: int) -> None:
    await asyncio.sleep(45)
    game = _DILEMMAS.get(game_id)
    if game and not game.closed:
        await _resolve_dilemma(bot, db, game)


@router.message(Command("дилемма", "dilemma", "крыса"))
async def cmd_dilemma(message: Message, bot: Bot, db: Database) -> None:
    global _DILEMMA_SEQ
    if not message.from_user:
        return
    if not await _is_admin(message, bot):
        await message.reply("🐀 Запускать дилемму может только админ чата!")
        return
    u1 = message.from_user
    n1 = _display_name(u1.username, u1.full_name)
    await db.upsert_user(message.chat.id, u1.id, u1.username or "", u1.full_name)

    _DILEMMA_SEQ += 1
    gid = _DILEMMA_SEQ
    game = DilemmaGame(game_id=gid, chat_id=message.chat.id, p1_id=u1.id, p1_name=n1)
    _DILEMMAS[gid] = game

    sent = await message.reply(
        f"🐀 <b>ДИЛЕММА ЗАКЛЮЧЁННОГО (БАНК: 40 б.)</b>\n"
        f"Игрок 1: {html.escape(n1)}\n"
        f"Игрок 2: <i>ждём добровольца...</i>",
        parse_mode="HTML",
        reply_markup=_dilemma_kb(game),
    )
    game.message_id = sent.message_id
    asyncio.create_task(_expire_dilemma(bot, db, gid))


@router.callback_query(F.data.startswith("dil:"))
async def cb_dilemma(callback: CallbackQuery, bot: Bot, db: Database) -> None:
    if not callback.data or not callback.from_user:
        return
    parts = callback.data.split(":")
    action, gid = parts[1], int(parts[2])
    game = _DILEMMAS.get(gid)
    if not game or game.closed:
        await callback.answer("Эта дилемма уже закрыта!", show_alert=True)
        return

    user = callback.from_user
    if action == "join":
        if user.id == game.p1_id:
            await callback.answer("Нельзя играть с самим собой!", show_alert=True)
            return
        if game.p2_id is not None:
            await callback.answer("Второй игрок уже зашёл!", show_alert=True)
            return
        game.p2_id = user.id
        game.p2_name = _display_name(user.username, user.full_name)
        await db.upsert_user(game.chat_id, user.id, user.username or "", user.full_name)
        await callback.answer("Ты в игре! Делай тайный выбор.")
        if callback.message:
            await callback.message.edit_text(
                f"🐀 <b>ДИЛЕММА ЗАКЛЮЧЁННОГО (БАНК: 40 б.)</b>\n"
                f"Игрок 1: {html.escape(game.p1_name)}\n"
                f"Игрок 2: {html.escape(game.p2_name)}\n\n"
                f"<i>Оба жмите тайный выбор (45 сек.):</i>",
                parse_mode="HTML",
                reply_markup=_dilemma_kb(game),
            )
        return

    if action == "pick":
        choice = parts[3]
        if user.id not in (game.p1_id, game.p2_id):
            await callback.answer("Ты не участвуешь в этой дилемме!", show_alert=True)
            return
        if user.id in game.choices:
            await callback.answer("Ты уже сделал выбор, жди второго!", show_alert=True)
            return
        game.choices[user.id] = choice
        await callback.answer("Выбор тайно зафиксирован!", show_alert=True)
        if len(game.choices) == 2:
            await _resolve_dilemma(bot, db, game)


# ---------------------------------------------------------------------------
# 2. /барабан (6-chamber Russian Roulette)
# ---------------------------------------------------------------------------

@dataclass
class DrumGame:
    game_id: int
    chat_id: int
    bullet_pos: int
    clicks: int = 0
    earned: dict[int, int] = field(default_factory=dict)
    names: dict[int, str] = field(default_factory=dict)
    message_id: Optional[int] = None
    closed: bool = False


_DRUM_SEQ = 0
_DRUMS: dict[int, DrumGame] = {}


def _drum_kb(game: DrumGame) -> InlineKeyboardMarkup:
    left = 6 - game.clicks
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"🔫 Спустить курок (+10 б.) • {left}/6",
                    callback_data=f"drum:pull:{game.game_id}",
                )
            ]
        ]
    )


async def _expire_drum(bot: Bot, game_id: int) -> None:
    await asyncio.sleep(45)
    game = _DRUMS.pop(game_id, None)
    if not game or game.closed:
        return
    game.closed = True
    if game.message_id:
        try:
            await bot.edit_message_text(
                chat_id=game.chat_id,
                message_id=game.message_id,
                text="🔫 <b>БАРАБАН ОСТАНОВЛЕН</b>\nВсе зассали докрутить до патрона — накликанные баллы остаются у вас.",
                parse_mode="HTML",
            )
        except Exception:
            pass


@router.message(Command("барабан", "drum", "курок"))
async def cmd_drum(message: Message, bot: Bot) -> None:
    if not await _is_admin(message, bot):
        await message.reply("⚖️ Запускать барабан могут только админы чата!")
        return
    global _DRUM_SEQ
    _DRUM_SEQ += 1
    gid = _DRUM_SEQ
    game = DrumGame(
        game_id=gid,
        chat_id=message.chat.id,
        bullet_pos=random.randint(1, 6),
    )
    _DRUMS[gid] = game
    sent = await message.reply(
        "🔫 <b>РУССКАЯ РУЛЕТКА НА ЖАДНОСТЬ</b>\n"
        "В барабане 1 патрон на 6 слотов.\n"
        "Каждый холостой щелчок даёт <b>+10 б.</b>! Кто словит пулю — теряет всё накликанное и ловит клоуна на 3 мин.",
        parse_mode="HTML",
        reply_markup=_drum_kb(game),
    )
    game.message_id = sent.message_id
    asyncio.create_task(_expire_drum(bot, gid))


@router.callback_query(F.data.startswith("drum:pull:"))
async def cb_drum_pull(callback: CallbackQuery, db: Database) -> None:
    if not callback.data or not callback.from_user:
        return
    gid = int(callback.data.split(":")[2])
    game = _DRUMS.get(gid)
    if not game or game.closed:
        await callback.answer("Этот барабан уже отстрелялся!", show_alert=True)
        return

    user = callback.from_user
    name = _display_name(user.username, user.full_name)
    await db.upsert_user(game.chat_id, user.id, user.username or "", user.full_name)

    game.clicks += 1
    game.names[user.id] = name

    if game.clicks >= game.bullet_pos:
        game.closed = True
        _DRUMS.pop(gid, None)
        lost = game.earned.get(user.id, 0)
        if lost > 0:
            await db.adjust_points(game.chat_id, user.id, -lost)
        await db.set_curse(game.chat_id, user.id, "parrot", 3)
        await callback.answer("💥 БАХ! Тебя унесло!", show_alert=True)
        if callback.message:
            await callback.message.edit_text(
                f"💥 <b>БАХ!! ПАТРОН В СЛОТЕ №{game.clicks}!</b>\n"
                f"💀 {html.escape(name)} доигрался — потерял <b>{lost} б.</b> из этого раунда и улетает в режим клоуна на 3 мин.!",
                parse_mode="HTML",
            )
        return

    game.earned[user.id] = game.earned.get(user.id, 0) + 10
    await db.adjust_points(game.chat_id, user.id, 10)
    await callback.answer("💨 Щёлк! Пусто! +10 б.")
    if callback.message:
        try:
            await callback.message.edit_text(
                f"🔫 <b>РУССКАЯ РУЛЕТКА НА ЖАДНОСТЬ</b>\n"
                f"💨 Последний выстрел: {html.escape(name)} выжил (+10 б.)!\n"
                f"Осталось слотов: <b>{6 - game.clicks}/6</b>",
                parse_mode="HTML",
                reply_markup=_drum_kb(game),
            )
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 3. /лутбокс (Blind Auction)
# ---------------------------------------------------------------------------

@dataclass
class LootboxGame:
    game_id: int
    chat_id: int
    current_bid: int = 0
    top_bidder_id: Optional[int] = None
    top_bidder_name: str = ""
    message_id: Optional[int] = None


_LOOT_SEQ = 0
_LOOTBOXES: dict[int, LootboxGame] = {}


def _lootbox_kb(game: LootboxGame) -> InlineKeyboardMarkup:
    next_bid = game.current_bid + 10
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"💰 Поставить {next_bid} б.",
                    callback_data=f"loot:bid:{game.game_id}",
                )
            ]
        ]
    )


async def _finish_lootbox(bot: Bot, db: Database, game_id: int) -> None:
    await asyncio.sleep(30)
    box = _LOOTBOXES.pop(game_id, None)
    if not box:
        return

    if box.top_bidder_id is None:
        text = "📦 <b>АУКЦИОН ЗАКРЫТ</b>\nНикто не поставил — загадочный ящик уехал обратно."
    else:
        prof = await db.get_user_profile(box.chat_id, box.top_bidder_id)
        if not prof or prof.points < box.current_bid:
            text = (
                f"📦 <b>АУКЦИОН СОРВАН!</b>\n"
                f"{html.escape(box.top_bidder_name)} слил бабки до конца торгов и не смог выкупить ящик!"
            )
        else:
            await db.adjust_points(box.chat_id, box.top_bidder_id, -box.current_bid)
            roll = random.random()
            n = html.escape(box.top_bidder_name)
            if roll < 0.30:
                bal = await db.adjust_points(box.chat_id, box.top_bidder_id, 100)
                prize = f"💎 <b>ДЖЕКПОТ!</b> Внутри лежало <b>+100 б.</b>! (баланс: {bal} б.)"
            elif roll < 0.55:
                grant_court_immunity(box.chat_id, box.top_bidder_id, minutes=60)
                prize = "🛡 <b>ЗОЛОТОЙ БИЛЕТ!</b> Иммунитет от /суд на <b>60 минут</b>!"
            elif roll < 0.80:
                await db.set_curse(box.chat_id, box.top_bidder_id, "wiretap", 3)
                prize = "🤡 <b>ЗАСАДА!</b> Внутри сидела <b>ПРОСЛУШКА</b> на 3 минуты!"
            else:
                await db.set_curse(box.chat_id, box.top_bidder_id, "parrot", 3)
                prize = "🦜 <b>СЮРПРИЗ!</b> Внутри сидел <b>КЛОУН-ПОПУГАЙ</b> на 3 минуты!"
            text = (
                f"📦 <b>ЛУТБОКС ВСКРЫТ!</b>\n"
                f"🏆 Выкупил: {n} за <b>{box.current_bid} б.</b>\n\n"
                f"{prize}"
            )

    if box.message_id:
        try:
            await bot.edit_message_text(
                chat_id=box.chat_id, message_id=box.message_id, text=text, parse_mode="HTML"
            )
            return
        except Exception:
            pass
    await bot.send_message(box.chat_id, text, parse_mode="HTML")


@router.message(Command("лутбокс", "коробка", "lootbox"))
async def cmd_lootbox(message: Message, bot: Bot, db: Database) -> None:
    global _LOOT_SEQ
    if not await _is_admin(message, bot):
        await message.reply("📦 Запускать аукцион лутбокса может только админ чата!")
        return
    _LOOT_SEQ += 1
    gid = _LOOT_SEQ
    box = LootboxGame(game_id=gid, chat_id=message.chat.id)
    _LOOTBOXES[gid] = box

    sent = await message.reply(
        "📦 <b>ЗАКРЫТЫЙ ЛУТБОКС НА АУКЦИОНЕ!</b>\n"
        "Внутри: 💎 +100 б., 🛡 Иммунитет на час, 🤡 Прослушка или 🦜 Клоун.\n"
        "⏳ Торги идут <b>30 сек.</b>! Кто больше поставит — того и коробка.",
        parse_mode="HTML",
        reply_markup=_lootbox_kb(box),
    )
    box.message_id = sent.message_id
    asyncio.create_task(_finish_lootbox(bot, db, gid))


@router.callback_query(F.data.startswith("loot:bid:"))
async def cb_lootbox_bid(callback: CallbackQuery, db: Database) -> None:
    if not callback.data or not callback.from_user:
        return
    gid = int(callback.data.split(":")[2])
    box = _LOOTBOXES.get(gid)
    if not box:
        await callback.answer("Аукцион уже закрыт!", show_alert=True)
        return

    user = callback.from_user
    next_bid = box.current_bid + 10
    await db.upsert_user(box.chat_id, user.id, user.username or "", user.full_name)
    prof = await db.get_user_profile(box.chat_id, user.id)
    have = prof.points if prof else 0
    if have < next_bid:
        await callback.answer(
            f"Не хватает баллов! Нужно {next_bid} б., у тебя {have}.", show_alert=True
        )
        return

    box.current_bid = next_bid
    box.top_bidder_id = user.id
    box.top_bidder_name = _display_name(user.username, user.full_name)
    await callback.answer(f"Ставка принята: {next_bid} б.!")
    if callback.message:
        try:
            await callback.message.edit_text(
                f"📦 <b>ЗАКРЫТЫЙ ЛУТБОКС НА АУКЦИОНЕ!</b>\n"
                f"💰 Лидирует: <b>{html.escape(box.top_bidder_name)}</b> — <b>{box.current_bid} б.</b>\n"
                f"Внутри: 💎 +100 б., 🛡 Иммунитет на час, 🤡 Прослушка или 🦜 Клоун.",
                parse_mode="HTML",
                reply_markup=_lootbox_kb(box),
            )
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 4. /дебаты (Debate Battle on 30 pts)
# ---------------------------------------------------------------------------

@dataclass
class DebateGame:
    game_id: int
    chat_id: int
    topic: str
    side_a_label: str
    side_b_label: str
    a_id: Optional[int] = None
    a_name: str = ""
    b_id: Optional[int] = None
    b_name: str = ""
    arg_a: Optional[str] = None
    arg_b: Optional[str] = None
    arg_event: asyncio.Event = field(default_factory=asyncio.Event)
    message_id: Optional[int] = None
    closed: bool = False


_DEBATE_SEQ = 0
_DEBATES: dict[int, DebateGame] = {}


def capture_debate_arg(chat_id: int, user_id: int, text: str) -> bool:
    """Capture a debate argument if user is in an active debate waiting for args."""
    for game in list(_DEBATES.values()):
        if game.closed or game.chat_id != chat_id:
            continue
        if game.a_id is None or game.b_id is None:
            continue
        if user_id == game.a_id and game.arg_a is None:
            game.arg_a = text[:280]
            if game.arg_b is not None:
                game.arg_event.set()
            return True
        if user_id == game.b_id and game.arg_b is None:
            game.arg_b = text[:280]
            if game.arg_a is not None:
                game.arg_event.set()
            return True
    return False


def _debate_kb(game: DebateGame) -> InlineKeyboardMarkup:
    a_txt = f"🔥 {game.side_a_label}" + (f" ({game.a_name[:12]})" if game.a_id else "")
    b_txt = f"❄️ {game.side_b_label}" + (f" ({game.b_name[:12]})" if game.b_id else "")
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=a_txt, callback_data=f"deb:join:{game.game_id}:A"),
                InlineKeyboardButton(text=b_txt, callback_data=f"deb:join:{game.game_id}:B"),
            ]
        ]
    )


async def _run_debate_lifecycle(
    bot: Bot, db: Database, brain: TribunalBrain, game_id: int
) -> None:
    # Wait up to 45s for two players to join.
    for _ in range(45):
        await asyncio.sleep(1)
        game = _DEBATES.get(game_id)
        if not game or game.closed:
            return
        if game.a_id is not None and game.b_id is not None:
            break

    game = _DEBATES.get(game_id)
    if not game or game.closed:
        return

    if game.a_id is None or game.b_id is None:
        game.closed = True
        _DEBATES.pop(game_id, None)
        if game.message_id:
            try:
                await bot.edit_message_text(
                    chat_id=game.chat_id,
                    message_id=game.message_id,
                    text=f"🎙 <b>ДЕБАТЫ ОТМЕНЕНЫ</b>\nНе набралось двух спорщиков на тему: <i>{html.escape(game.topic)}</i>",
                    parse_mode="HTML",
                )
            except Exception:
                pass
        return

    # Both joined -> 35s to write 1 argument each.
    try:
        await bot.edit_message_text(
            chat_id=game.chat_id,
            message_id=game.message_id,
            text=(
                f"🎙 <b>ДЕБАТЫ НАЧАЛИСЬ! (Приз: +30 б.)</b>\n"
                f"📌 <b>Тема:</b> {html.escape(game.topic)}\n"
                f"🔥 <b>{html.escape(game.side_a_label)}:</b> {html.escape(game.a_name)}\n"
                f"❄️ <b>{html.escape(game.side_b_label)}:</b> {html.escape(game.b_name)}\n\n"
                f"⏳ <i>У обоих есть 35 сек. написать по ОДНОМУ сообщению-аргументу прямо в чат!</i>"
            ),
            parse_mode="HTML",
        )
    except Exception:
        pass

    try:
        await asyncio.wait_for(game.arg_event.wait(), timeout=35)
    except asyncio.TimeoutError:
        pass

    game.closed = True
    _DEBATES.pop(game_id, None)

    arg_a = game.arg_a or "[промолчал и слился]"
    arg_b = game.arg_b or "[промолчал и слился]"
    winner_side, verdict = await brain.judge_debate(
        game.topic,
        game.a_name,
        game.side_a_label,
        arg_a,
        game.b_name,
        game.side_b_label,
        arg_b,
    )
    win_id = game.a_id if winner_side == "A" else game.b_id
    win_name = game.a_name if winner_side == "A" else game.b_name
    bal = await db.adjust_points(game.chat_id, win_id, 30)

    await bot.send_message(
        game.chat_id,
        f"🎙 <b>ИТОГИ ДЕБАТОВ</b>\n"
        f"📌 <i>{html.escape(game.topic)}</i>\n\n"
        f"🔥 {html.escape(game.a_name)}: «{html.escape(arg_a[:120])}»\n"
        f"❄️ {html.escape(game.b_name)}: «{html.escape(arg_b[:120])}»\n\n"
        f"⚖️ {html.escape(verdict)}\n\n"
        f"🏆 <b>Победитель:</b> {html.escape(win_name)} (+30 б., баланс: {bal} б.)",
        parse_mode="HTML",
        reply_to_message_id=game.message_id,
    )


@router.message(Command("дебаты", "debate"))
async def cmd_debate(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    global _DEBATE_SEQ
    if not await _is_admin(message, bot):
        await message.reply("🎙 Запускать дебаты может только админ чата!")
        return
    parts = (message.text or "").split(maxsplit=1)
    custom_topic = parts[1].strip() if len(parts) > 1 else ""
    context = await db.get_recent_context(message.chat.id, limit=25)
    topic, side_a, side_b = await brain.generate_debate_topic(context, custom_topic=custom_topic)
    _DEBATE_SEQ += 1
    gid = _DEBATE_SEQ
    game = DebateGame(
        game_id=gid,
        chat_id=message.chat.id,
        topic=topic,
        side_a_label=side_a,
        side_b_label=side_b,
    )
    _DEBATES[gid] = game

    sent = await message.reply(
        f"🎙 <b>ДЕБАТЫ ЧАТА (ПРИЗ: +30 б.)</b>\n"
        f"📌 <b>Тема:</b> {html.escape(topic)}\n\n"
        f"Выбирайте сторону кнопками ниже (45 сек. на набор):",
        parse_mode="HTML",
        reply_markup=_debate_kb(game),
    )
    game.message_id = sent.message_id
    asyncio.create_task(_run_debate_lifecycle(bot, db, brain, gid))


@router.callback_query(F.data.startswith("deb:join:"))
async def cb_debate_join(callback: CallbackQuery, db: Database) -> None:
    if not callback.data or not callback.from_user:
        return
    parts = callback.data.split(":")
    gid, side = int(parts[2]), parts[3]
    game = _DEBATES.get(gid)
    if not game or game.closed:
        await callback.answer("Дебаты уже начались или закрыты!", show_alert=True)
        return

    user = callback.from_user
    if user.id in (game.a_id, game.b_id):
        await callback.answer("Ты уже выбрал сторону!", show_alert=True)
        return

    name = _display_name(user.username, user.full_name)
    await db.upsert_user(game.chat_id, user.id, user.username or "", user.full_name)

    if side == "A":
        if game.a_id is not None:
            await callback.answer("Эта сторона уже занята!", show_alert=True)
            return
        game.a_id = user.id
        game.a_name = name
    else:
        if game.b_id is not None:
            await callback.answer("Эта сторона уже занята!", show_alert=True)
            return
        game.b_id = user.id
        game.b_name = name

    await callback.answer(f"Ты за сторону {side}!")
    if callback.message and (game.a_id is None or game.b_id is None):
        try:
            await callback.message.edit_reply_markup(reply_markup=_debate_kb(game))
        except Exception:
            pass
