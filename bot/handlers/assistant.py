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
