"""Bot entrypoint."""

from __future__ import annotations

import asyncio
import html
import logging
import os
import sys

import certifi
from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand

os.environ.setdefault("SSL_CERT_FILE", certifi.where())

from bot.config import load_settings
from bot.db import Database
from bot.handlers import assistant, chaos, council, court, fun, games, roast
from bot.handlers.court import restore_chat_tag
from bot.llm import TribunalBrain
from bot.middleware import CooldownMiddleware


async def _expired_titles_watcher(bot: Bot, db: Database) -> None:
    """Periodically restore previous Telegram tags when temporary shame tags expire."""
    while True:
        await asyncio.sleep(15)
        try:
            expired = await db.get_expired_titles()
            for chat_id, user_id, name, _ in expired:
                _, prev_tag = await db.clear_title_and_get_prev(chat_id, user_id)
                restored = await restore_chat_tag(bot, chat_id, user_id, prev_tag)
                if restored:
                    note = (
                        f" (вернул «{html.escape(prev_tag)}»)"
                        if prev_tag
                        else " (тег снят)"
                    )
                    try:
                        await bot.send_message(
                            chat_id,
                            f"🕊 Время позора истекло — тег {html.escape(name)} восстановлен{note}.",
                            parse_mode="HTML",
                        )
                    except Exception:
                        pass
        except Exception as exc:
            logging.debug("Expired titles watcher error: %s", exc)


async def _embeddings_backfill_watcher(db: Database, brain: TribunalBrain) -> None:
    """Quietly backfill semantic RAG embeddings for older chat messages."""
    await asyncio.sleep(10)
    while True:
        try:
            if not brain.can_run_background():
                await asyncio.sleep(15)
                continue
            batch = await db.get_unembedded_messages(limit=20)
            if not batch:
                await asyncio.sleep(120)
                continue
            for msg_id, chat_id, txt in batch:
                vec = await brain.embed_text(txt)
                if vec:
                    await db.save_message_embedding(msg_id, chat_id, vec)
                await asyncio.sleep(0.25)
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logging.debug("Embeddings backfill error: %s", exc)
            await asyncio.sleep(60)


async def _memory_consolidation_watcher(db: Database, brain: TribunalBrain) -> None:
    """Periodically deduplicate user_memory facts and expire stale temporary events (TTL)."""
    await asyncio.sleep(120)
    while True:
        try:
            if not brain.can_run_background():
                await asyncio.sleep(15)
                continue
            stale = await db.get_stale_user_memories(
                min_age_seconds=259200, min_length=220, limit=10
            )
            for row in stale:
                cleaned = await brain.consolidate_memory_with_ttl(
                    author_name=str(row["display_name"]),
                    existing_facts=str(row["facts_text"]),
                )
                if cleaned:
                    await db.update_consolidated_user_memory(
                        int(row["chat_id"]), int(row["user_id"]), cleaned
                    )
                await asyncio.sleep(0.5)

            for r_row in await db.get_stale_user_relations(
                min_age_seconds=259200, min_length=150, limit=10
            ):
                cleaned_rel = await brain.consolidate_relations_or_glossary(
                    "relations", str(r_row["display_name"]), str(r_row["relations"])
                )
                if cleaned_rel:
                    await db.set_user_relations(
                        int(r_row["chat_id"]), int(r_row["user_id"]), cleaned_rel
                    )
                await asyncio.sleep(0.5)

            for g_cid, g_txt in await db.list_chat_glossaries(min_length=260):
                cleaned_gloss = await brain.consolidate_relations_or_glossary(
                    "glossary", f"Чат {g_cid}", g_txt
                )
                if cleaned_gloss:
                    await db.set_chat_glossary(g_cid, cleaned_gloss)
                await asyncio.sleep(0.5)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logging.debug("Memory TTL consolidation error: %s", exc)
        await asyncio.sleep(21600)


async def _nightly_maintenance_watcher(bot: Bot, db: Database) -> None:
    """Create compressed DB backups daily and reconcile left/kicked users every 12h."""
    import time as _time

    await asyncio.sleep(180)
    last_backup = 0.0
    while True:
        try:
            now = _time.monotonic()
            if now - last_backup >= 86400 or last_backup == 0.0:
                gz_path = await db.create_gzip_backup(backup_dir="backups", keep=7)
                if gz_path:
                    logging.info("Создан бэкап БД: %s", gz_path)
                last_backup = now

            removed = 0
            for cid, uid, _lbl in await db.list_all_chat_users():
                try:
                    m = await bot.get_chat_member(cid, uid)
                    if m.status in ("left", "kicked"):
                        prof = await db.get_user_profile(cid, uid)
                        if prof and prof.points > 0:
                            await db.adjust_treasury(cid, prof.points)
                        await db.remove_chat_user(cid, uid)
                        removed += 1
                except asyncio.CancelledError:
                    raise
                except Exception:
                    pass
                await asyncio.sleep(0.15)
            if removed:
                logging.info("Авто-сверка ливеров: удалено %d вышедших участников", removed)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logging.warning("Nightly maintenance error: %s", exc)
        await asyncio.sleep(43200)


async def _daily_message_cleanup(db: Database) -> None:
    """Prune messages older than 24h once per day (preserving users, points, and cases)."""
    while True:
        try:
            deleted = await db.prune_old_messages(max_age_seconds=86400)
            if deleted:
                logging.info("Ежедневная чистка БД: удалено %d старых сообщений", deleted)
        except Exception as exc:
            logging.warning("Daily message cleanup error: %s", exc)
        await asyncio.sleep(86400)


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    settings = load_settings()
    if not settings.bot_token:
        logging.error("BOT_TOKEN не задан! Скопируй .env.example в .env и впиши токен.")
        sys.exit(1)

    db = Database(settings.db_path, starting_points=settings.starting_points)
    await db.connect()

    brain = TribunalBrain(
        api_key=settings.gemini_api_key,
        model=settings.gemini_model,
        proxy=settings.gemini_proxy,
        groq_api_key=settings.groq_api_key,
        groq_model=settings.groq_model,
        openrouter_api_key=settings.openrouter_api_key,
        openrouter_model=settings.openrouter_model,
    )
    await brain.attach_and_load_stats(db)

    bot = Bot(token=settings.bot_token)
    dp = Dispatcher()
    dp["db"] = db
    dp["brain"] = brain
    dp["settings"] = settings

    mw = CooldownMiddleware()
    dp.message.middleware(mw)
    dp.callback_query.middleware(mw)
    dp.include_router(court.router)
    dp.include_router(chaos.router)
    dp.include_router(games.router)
    dp.include_router(council.router)
    dp.include_router(fun.router)
    dp.include_router(assistant.router)
    dp.include_router(roast.router)

    watcher_task = asyncio.create_task(_expired_titles_watcher(bot, db))
    cleanup_task = asyncio.create_task(_daily_message_cleanup(db))
    backfill_task = asyncio.create_task(_embeddings_backfill_watcher(db, brain))
    mem_ttl_task = asyncio.create_task(_memory_consolidation_watcher(db, brain))
    maint_task = asyncio.create_task(_nightly_maintenance_watcher(bot, db))
    try:
        await bot.set_my_commands(
            [
                BotCommand(command="sud", description="⚖️ Завести суд (реплаем)"),
                BotCommand(command="bs", description="🤡 Переводчик с пиздабольского"),
                BotCommand(command="factcheck", description="🔎 Фактчек утверждения через поиск"),
                BotCommand(command="polygraph", description="📈 Полиграф на отмазку"),
                BotCommand(command="spravka", description="🏥 Выписка из дурки"),
                BotCommand(command="dossier", description="🗂 Личное дело и баллы"),
                BotCommand(command="pardon", description="🕊 Помиловать (админам)"),
                BotCommand(command="summary", description="📝 Саммари чата (по часам/мин)"),
                BotCommand(command="quote", description="🖼 Цитата великих людей"),
                BotCommand(command="quotes", description="📚 Цитатник чата и профиль цитат"),
                BotCommand(command="flipflop", description="👟 Детектор переобувания"),
                BotCommand(command="fight", description="🥊 Разбор срача как в UFC"),
                BotCommand(command="roast_ava", description="👀 Прожарка аватарки"),
                BotCommand(command="roast_pic", description="🔍 Разбор любой фотки или скрина"),
                BotCommand(command="fake", description="🕵️‍♂️ Слив фейк-переписки"),
                BotCommand(command="ship", description="💍 Поженить двоих в ЗАГСе"),
                BotCommand(command="news", description="📰 Газета «Вечерний пиздёж»"),
                BotCommand(command="top", description="🏆 Доска позора и богачей"),
                BotCommand(command="doeb", description="🤨 Доёб с нихуя"),
                BotCommand(command="duel", description="🔫 Дуэль на 20 баллов"),
                BotCommand(command="rob", description="🥷 Ограбить кента"),
                BotCommand(command="roulette", description="🎰 Казино на баллы"),
                BotCommand(command="lottery", description="🎟 Лотерея чата (админам)"),
                BotCommand(command="dilemma", description="🐀 Дилемма: поделить/крысануть"),
                BotCommand(command="drum", description="🔫 Барабан на жадность"),
                BotCommand(command="lootbox", description="📦 Аукцион лутбокса"),
                BotCommand(command="debate", description="🎙 Дебаты чата на 30 б."),
                BotCommand(command="shop", description="🛒 Магазин читов"),
                BotCommand(command="breaking", description="📺 Срочный выпуск ПЗДЦ TV"),
                BotCommand(command="tarot", description="🔮 Карта Таро дня"),
                BotCommand(command="consilium", description="🩺 Советы Бати, Цыгана и Гопника"),
                BotCommand(command="startup", description="🚀 Стартап для двух кентов"),
                BotCommand(command="noble", description="🎩 На слог дворянина XIX века"),
                BotCommand(command="toast", description="🥂 Тост за кента"),
                BotCommand(command="scan", description="🩻 Рентген похуизма и духоты"),
                BotCommand(command="movie", description="🎬 Блокбастер про ваш чат"),
                BotCommand(command="curse", description="🪄 Бытовое проклятие"),
                BotCommand(command="book", description="📕 Обложка книги кента"),
                BotCommand(command="sendoff", description="👋 Изощрённый посыл"),
                BotCommand(command="wyr", description="⚖️ Что бы ты выбрал?"),
                BotCommand(command="recipe", description="👨‍🍳 Рецепт имени кента"),
                BotCommand(command="fine", description="🚓 Штраф ГИБДД чата"),
                BotCommand(command="passport", description="🪪 Паспорт гражданина чата"),
                BotCommand(command="bet", description="📈 Тотализатор (ставки на события)"),
                BotCommand(command="daily", description="🎁 Ежедневный бонус (баллы)"),
                BotCommand(command="treasury", description="🏦 Общак чата"),
                BotCommand(command="raid", description="🏴‍☠️ Рейд на общак (3+ чел.)"),
                BotCommand(command="fanfic", description="🎬 Фанфик по переписке чата"),
                BotCommand(command="bait", description="🔥 Провокационный вброс для срача"),
                BotCommand(command="interrogation", description="🕵️ Блиц-допрос кента (3 вопроса)"),
                BotCommand(command="achievements", description="🏅 Ачивки и достижения"),
                BotCommand(command="chatter", description="🗣 Вкл/выкл ответы бота на реплаи (адм.)"),
                BotCommand(command="status", description="🩺 Статус бота и лимиты нейронок (адм.)"),
                BotCommand(command="ignore", description="🔇 Игнорировать юзера (кроме /суд, адм.)"),
                BotCommand(command="amnesty", description="🕊 Снять все наказания в чате (адм.)"),
                BotCommand(command="admin", description="🎛 Админ-панель и пульт (адм.)"),
                BotCommand(command="bounty", description="🎯 Заказ на голову из общака (адм.)"),
                BotCommand(command="execute", description="🎡 Колесо казни (адм.)"),
                BotCommand(command="oblava", description="🚨 Облава на молчунов (адм.)"),
                BotCommand(command="intel", description="🕵️ Разведка по чату в ЛС (адм.)"),
                BotCommand(command="logs", description="📜 Системные логи бота (рут)"),
                BotCommand(command="help", description="❓ Все команды (в т.ч. русские)"),
            ]
        )
    except Exception as exc:
        logging.warning("Could not set bot commands menu: %s", exc)

    logging.info("Трибунал запущен! (Gemini %s)", "включён" if settings.gemini_api_key else "без ключа — режим шаблонов")
    try:
        await dp.start_polling(
            bot,
            allowed_updates=["message", "callback_query", "chat_member"],
        )
    finally:
        watcher_task.cancel()
        cleanup_task.cancel()
        backfill_task.cancel()
        mem_ttl_task.cancel()
        maint_task.cancel()
        await brain.flush_stats()
        await db.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
