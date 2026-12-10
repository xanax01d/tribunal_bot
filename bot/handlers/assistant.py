"""Useful LLM assistant commands: live web search, document/YouTube breakdown, and clean catchup digest."""

from __future__ import annotations

import asyncio
import html
import io
import logging
from typing import Optional

from aiogram import Bot, Router
from aiogram.filters import Command
from aiogram.types import Document, Message

from bot.config import is_root_user
from bot.db import Database
from bot.handlers.roast import _send_smooth_reply
from bot.llm import TribunalBrain, _extract_youtube_video_id, extract_text_from_document

logger = logging.getLogger(__name__)
router = Router(name="assistant")

_MAX_DOC_BYTES = 5 * 1024 * 1024
_SUPPORTED_DOC_EXTS = {
    "txt",
    "md",
    "py",
    "js",
    "ts",
    "json",
    "csv",
    "log",
    "yaml",
    "yml",
    "ini",
    "cfg",
    "html",
    "htm",
    "xhtml",
    "xml",
    "sql",
    "sh",
    "docx",
    "pdf",
}


def _display_name(username: Optional[str], full_name: str) -> str:
    clean_full = (full_name or "").strip()
    if clean_full:
        return clean_full
    return (username or "").lstrip("@") or "Участник"


@router.message(Command("найди", "гугл", "web", "websearch"))
async def cmd_web_search(
    message: Message, brain: TribunalBrain
) -> None:
    if not message.from_user:
        return
    parts = (message.text or "").split(maxsplit=1)
    query = parts[1].strip() if len(parts) > 1 else ""
    if not query and message.reply_to_message:
        query = (message.reply_to_message.text or message.reply_to_message.caption or "").strip()
    if not query:
        await message.reply(
            "Напиши запрос после команды или ответь реплаем на вопрос: <code>/найди курс биткоина</code>",
            parse_mode="HTML",
        )
        return

    wait_msg = await message.reply("🔎 Ищу актуальную информацию в интернете…")
    author_name = _display_name(message.from_user.username, message.from_user.full_name)
    reply_text = await brain.answer_with_web_search(query, author_name=author_name)
    try:
        await wait_msg.delete()
    except Exception:
        pass
    await _send_smooth_reply(message, reply_text)


@router.message(Command("документ", "doc", "pdf", "yt", "youtube"))
async def cmd_analyze_doc_or_yt(
    message: Message, bot: Bot, brain: TribunalBrain
) -> None:
    if not message.from_user:
        return
    parts = (message.text or message.caption or "").split(maxsplit=1)
    raw_arg = parts[1].strip() if len(parts) > 1 else ""
    reply_msg = message.reply_to_message

    # 1. Check document attachment (current message or replied message)
    doc: Optional[Document] = message.document or (reply_msg.document if reply_msg else None)
    if doc:
        fname = (doc.file_name or "document.txt").strip()
        ext = fname.rsplit(".", 1)[-1].lower() if "." in fname else ""
        if ext and ext not in _SUPPORTED_DOC_EXTS:
            await message.reply(
                f"Формат <code>.{html.escape(ext)}</code> пока не поддерживается. "
                "Принимаю: txt, md, pdf, docx, csv, json, html, xml, код и логи.",
                parse_mode="HTML",
            )
            return
        if int(doc.file_size or 0) > _MAX_DOC_BYTES:
            await message.reply("Файл слишком большой (лимит 5 МБ).")
            return

        wait_msg = await message.reply(f"📄 Читаю документ <code>{html.escape(fname)}</code>…", parse_mode="HTML")
        try:
            buf = io.BytesIO()
            await bot.download(doc, destination=buf)
            raw_bytes = buf.getvalue()
        except Exception as exc:
            logger.debug("Document download failed: %s", exc)
            try:
                await wait_msg.edit_text("Не удалось скачать файл из Telegram — попробуй ещё раз.")
            except Exception:
                pass
            return
        extracted = await asyncio.to_thread(extract_text_from_document, raw_bytes, fname)
        if not extracted:
            try:
                await wait_msg.edit_text(
                    "Не удалось извлечь текст из файла (возможно, PDF состоит из сканов/картинок)."
                )
            except Exception:
                pass
            return

        reply_text = await brain.summarize_document_content(
            extracted, filename=fname, question=raw_arg
        )
        try:
            await wait_msg.delete()
        except Exception:
            pass
        await _send_smooth_reply(message, reply_text)
        return

    # 2. Check YouTube URL in command arg or replied message
    reply_txt = (reply_msg.text or reply_msg.caption or "").strip() if reply_msg else ""
    probe = raw_arg or reply_txt
    if not _extract_youtube_video_id(probe) and reply_txt:
        probe = f"{raw_arg}\n{reply_txt}"

    if _extract_youtube_video_id(probe):
        wait_msg = await message.reply("🎬 Достаю субтитры и описание с YouTube…")
        yt_ctx = await brain.fetch_youtube_context(probe)
        if not yt_ctx:
            try:
                await wait_msg.edit_text("Не удалось получить данные ролика (нет субтитров или ролик закрыт).")
            except Exception:
                pass
            return
        question = raw_arg if "http" not in raw_arg.lower() else ""
        reply_text = await brain.summarize_document_content(
            yt_ctx, filename="YouTube", question=question
        )
        try:
            await wait_msg.delete()
        except Exception:
            pass
        await _send_smooth_reply(message, reply_text)
        return

    await message.reply(
        "Ответь реплаем на файл (PDF/DOCX/TXT/код) или кинь YouTube-ссылку: "
        "<code>/документ [вопрос]</code> или <code>/yt https://youtu.be/...</code>",
        parse_mode="HTML",
    )


@router.message(Command("чтопропустил", "пропустил", "дайджест", "digest", "recap"))
async def cmd_clean_digest(
    message: Message, db: Database, brain: TribunalBrain
) -> None:
    if not message.from_user:
        return
    parts = (message.text or "").split(maxsplit=1)
    limit = 150
    if len(parts) > 1:
        try:
            limit = max(20, min(300, int(parts[1].strip())))
        except ValueError:
            pass

    wait_msg = await message.reply(f"📋 Собираю чистый дайджест последних {limit} сообщений…")
    messages = await db.get_recent_context(message.chat.id, limit=limit)
    digest = await brain.generate_clean_digest(messages)
    try:
        await wait_msg.delete()
    except Exception:
        pass
    await _send_smooth_reply(message, digest)


def _fmt_uptime(sec: int) -> str:
    d, rem = divmod(max(0, sec), 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    parts: list[str] = []
    if d:
        parts.append(f"{d}д")
    if h or d:
        parts.append(f"{h}ч")
    parts.append(f"{m}м")
    if not d and not h:
        parts.append(f"{s}с")
    return " ".join(parts)


@router.message(Command("health", "диагностика", "diag"))
async def cmd_health_diagnostics(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not message.from_user:
        return
    uid = message.from_user.id
    chat_id = message.chat.id
    allowed = is_root_user(message.from_user)
    if not allowed and message.chat.type in ("group", "supergroup"):
        try:
            m = await bot.get_chat_member(chat_id, uid)
            allowed = m.status in ("administrator", "creator")
        except Exception:
            allowed = False
    if not allowed:
        await message.reply("🩺 Диагностика доступна только админам чата.")
        return

    rep = brain.get_status_report()
    diag = await db.get_diagnostics_stats(
        chat_id if message.chat.type in ("group", "supergroup") else None
    )
    emb_total = diag["emb_total"]
    emb_done = diag["emb_done"]
    rag_pct = int((emb_done * 100) / emb_total) if emb_total > 0 else 100
    db_mb = diag["db_size_bytes"] / (1024 * 1024)

    cooldowns: dict[str, int] = rep.get("cooldowns") or {}
    stats: dict[str, dict[str, int]] = rep.get("stats") or {}
    model_lines: list[str] = []
    # Sort models by ok count desc, then err count
    sorted_models = sorted(
        stats.items(),
        key=lambda kv: (int(kv[1].get("ok", 0)), -int(kv[1].get("err", 0))),
        reverse=True,
    )
    for mname, st in sorted_models[:8]:
        ok = int(st.get("ok", 0))
        err = int(st.get("err", 0))
        tot_ms = int(st.get("total_ms", 0))
        avg_ms = (tot_ms // ok) if ok > 0 else 0
        cd_sec = cooldowns.get(mname, 0)
        cd_note = f" | ⏸ {cd_sec}с" if cd_sec > 0 else ""
        icon = "🟢" if ok > 0 and cd_sec == 0 else ("🟡" if cd_sec > 0 else "🔴")
        model_lines.append(
            f"{icon} <code>{html.escape(mname)}</code>: {ok} ok / {err} err"
            + (f" (~{avg_ms} мс)" if avg_ms else "")
            + cd_note
        )
    if not model_lines:
        model_lines.append("<i>Запросов к моделям ещё не было.</i>")

    providers = []
    if rep.get("openrouter_configured"):
        providers.append("OpenRouter")
    if rep.get("groq_configured"):
        providers.append(f"Groq×{rep.get('groq_keys_count', 1)}")
    if rep.get("gemini_configured"):
        providers.append(f"Gemini×{rep.get('gemini_keys_count', 1)}")

    text = (
        f"🩺 <b>ДИАГНОСТИКА ТРИБУНАЛА</b>\n"
        f"⏱ Аптайм: <b>{_fmt_uptime(int(rep.get('uptime_sec', 0)))}</b>\n"
        f"💾 БД: <b>{db_mb:.2f} МБ</b> | Юзеры: <b>{diag['users_count']}</b> | "
        f"Сообщения: <b>{diag['messages_count']}</b>\n"
        f"🧠 RAG-индекс: <b>{emb_done}/{emb_total} ({rag_pct}%)</b> | "
        f"Досье: <b>{diag['memories_count']}</b> | Перки: <b>{diag['active_perks_count']}</b>\n"
        f"🔌 Провайдеры: <b>{', '.join(providers) or 'нет'}</b>\n"
        f"📊 Запросы: <b>{rep.get('total_requests', 0)}</b> | "
        f"Fallback: <b>{rep.get('fallback_uses', 0)}</b> | "
        f"Hedged wins: <b>{rep.get('hedged_wins', 0)}</b> | "
        f"Обрывы: <b>{rep.get('truncations', 0)}</b>\n\n"
        f"<b>Модели:</b>\n" + "\n".join(model_lines)
    )
    await message.reply(text, parse_mode="HTML")


@router.message(Command("запомни", "remember"))
async def cmd_remember_fact(
    message: Message, db: Database, brain: TribunalBrain
) -> None:
    if not message.from_user:
        return
    parts = (message.text or "").split(maxsplit=1)
    arg = parts[1].strip() if len(parts) > 1 else ""
    reply_msg = message.reply_to_message
    target_user = (
        reply_msg.from_user
        if reply_msg and reply_msg.from_user and not reply_msg.from_user.is_bot
        else message.from_user
    )
    fact_text = arg or ((reply_msg.text or reply_msg.caption or "").strip() if reply_msg else "")
    if len(fact_text) < 5:
        await message.reply(
            "Напиши факт после команды или ответь реплаем: <code>/запомни переехал в Питер</code>",
            parse_mode="HTML",
        )
        return
    chat_id = message.chat.id
    await db.upsert_user(
        chat_id, target_user.id, target_user.username or "", target_user.full_name
    )
    fvec = await brain.embed_text(fact_text)
    saved = await db.save_fact_archive(chat_id, target_user.id, fact_text, vec=fvec)
    hot = await db.get_user_memory(chat_id, target_user.id)
    clean_fact = fact_text.strip().lstrip("•-* ").strip()[:220]
    if clean_fact.lower() not in (hot or "").lower():
        new_hot = f"{hot}\n• {clean_fact}".strip() if hot else f"• {clean_fact}"
        if len(new_hot) <= 650:
            await db.set_user_memory(chat_id, target_user.id, new_hot)
    t_name = _display_name(target_user.username, target_user.full_name)
    if saved:
        await message.reply(
            f"🧠 Запомнил про <b>{html.escape(t_name)}</b>: «{html.escape(clean_fact)}»",
            parse_mode="HTML",
        )
    else:
        await message.reply(
            f"🧠 Этот факт про <b>{html.escape(t_name)}</b> уже есть в памяти.",
            parse_mode="HTML",
        )


@router.message(Command("забудь", "forget"))
async def cmd_forget_fact(
    message: Message, bot: Bot, db: Database
) -> None:
    if not message.from_user:
        return
    parts = (message.text or "").split(maxsplit=1)
    kw = parts[1].strip() if len(parts) > 1 else ""
    if len(kw) < 2:
        await message.reply(
            "Укажи ключевое слово факта для удаления: <code>/забудь Питер</code>",
            parse_mode="HTML",
        )
        return
    target_user = message.from_user
    if (
        message.reply_to_message
        and message.reply_to_message.from_user
        and message.reply_to_message.from_user.id != message.from_user.id
    ):
        allowed = is_root_user(message.from_user)
        if not allowed and message.chat.type in ("group", "supergroup"):
            try:
                m = await bot.get_chat_member(message.chat.id, message.from_user.id)
                allowed = m.status in ("administrator", "creator")
            except Exception:
                allowed = False
        if not allowed:
            await message.reply("🧹 Удалять чужие факты могут только админы.")
            return
        target_user = message.reply_to_message.from_user

    removed = await db.delete_fact_matching(message.chat.id, target_user.id, kw)
    t_name = _display_name(target_user.username, target_user.full_name)
    if removed:
        await message.reply(
            f"🧹 Удалил <b>{removed}</b> зап. по «{html.escape(kw)}» из памяти <b>{html.escape(t_name)}</b>.",
            parse_mode="HTML",
        )
    else:
        await message.reply(
            f"Не нашёл фактов с «{html.escape(kw)}» у {html.escape(t_name)}.",
            parse_mode="HTML",
        )
