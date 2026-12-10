<div align="center">

# ⚖️ CHAT TRIBUNAL

**A witty AI judge, media Swiss-army knife & chaos engine for friendly Telegram group chats**

[![Python](https://img.shields.io/badge/Python-3.12+-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![aiogram](https://img.shields.io/badge/aiogram-3.x-2CA5E0?style=for-the-badge&logo=telegram&logoColor=white)](https://docs.aiogram.dev/)
[![SQLite](https://img.shields.io/badge/SQLite-aiosqlite-003B57?style=for-the-badge&logo=sqlite&logoColor=white)](https://www.sqlite.org/)
[![LLM](https://img.shields.io/badge/LLM-OpenRouter%20%7C%20Gemini%20%7C%20Groq-8A2BE2?style=for-the-badge)](#llm-pipeline-architecture)
[![Pillow](https://img.shields.io/badge/Pillow-Cards%20%26%20Stickers-FF6F00?style=for-the-badge)](#content-roasts-games--media)
[![Media](https://img.shields.io/badge/Media-ffmpeg%20%2B%20yt--dlp-E62117?style=for-the-badge)](#video-downloader--url-reader)

**Language / Язык:** [🇷🇺 Русский](README.md) · [🇺🇸 English](README.en.md)

[Architecture](#-llm-pipeline-architecture) · [3-LLM Council & Memory](#-3-llm-council-skit-chronicle--follow-up-memory) · [Video & Links](#-video-downloader--url-reader) · [Commands](#-features--commands) · [Economy](#-economy--магазин) · [Admin](#-admin--llm-controls) · [Quick Start](#-quick-start)

</div>

---

> [!TIP]
> **Under the hood:** multi-provider LLM router (`OpenRouter` → `Gemini` → `Groq`) with `3.5s` hedged parallel racing, local SQLite semantic RAG (`256`-dim embeddings), 3-frame `ffmpeg` Vision for GIFs/stickers, Groq Whisper transcription, auto-downloading for TikTok/Reels/Shorts/X, and a full jury-trial economy.

| 🧠 **Resilient AI Stack** | 🧬 **Memory & Local RAG** | 🎬 **Media Engine** | ⚖️ **Trials, Games & Admin** |
| :--- | :--- | :--- | :--- |
| Hedged fallback to Groq (`3.5s`), error-aware routing (`429`/JSON/`5xx`), prompt caching, output sanitizer & injection guard | `user_memory` facts, `user_relations` graph, `chat_glossary` lore, `user_events` reminders & vector search | Auto-download TikTok, Reels, Shorts & X (deleting link msg), Vision on photos/GIFs/stickers, Whisper & `/ссылка` | Pillow mugshots & cards, `/общак` treasury & 3-page `/магазин`, secret admin `/совет` & DM `/админка` |

---

## 🧠 LLM Pipeline Architecture

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/en_1_dark.svg">
    <img alt="LLM Pipeline Architecture" src="docs/diagrams/en_1_light.svg">
  </picture>
</p>

<details>
<summary><b>Deep-dive into AI mechanisms</b></summary>

- **Multi-provider orchestration**: `OpenRouter` (`meta/muse-ember-1.1:free` default) → `Gemini` (rotating key pool) → `Groq` (`openai/gpt-oss-120b`).
- **Hedged Parallel Fallback & Circuit Breaker**: if primary OpenRouter takes longer than `3.5s`, a parallel request is fired to fast Groq — first valid JSON wins; models hitting `429` enter automatic cooldown (`15–60 min`) persisted across restarts.
- **2-Step ReAct Tool-Use & Live Grounding**: when context lacks facts, the LLM autonomously invokes internal tools (`search_chat`, `search_user`, `get_dossier`, `web_search`), live DuckDuckGo search, YouTube caption extraction, and PDF/DOCX/code parsing (with TTL cache).
- **Complexity Routing & Hidden CoT**: complex queries, code, and URLs route to `heavy` models with a hidden Chain-of-Thought (`"thought"`) field and dynamic context budgeting.
- **Thread Disentanglement & RAG v2**: reply/timing-based conversation thread disentanglement; hybrid RAG (`gemini-embedding-001`) with `±1` dialog window, `time-decay`, lexical boost, `coreference` tagging, and indexing of recognized images/stickers/voice notes.
- **2-Tier Long-Term Memory**: hot profile (`user_memory`) + deep semantic fact archive (`user_fact_archive`), slot conflict resolution, TTL consolidation (`user_memory`, `user_relations`, `chat_glossary`), `/запомни` & `/забудь`, and `user_events` follow-ups.
- **Hygiene & Quota Guard**: bigram anti-cliche retry, fallback-stub filtering, Telegram `<pre><code>` HTML rendering, hallucinated `@mention` guard, background Quota Guard, and nightly `.db.gz` backups + leaver reconciliation.

</details>

---

## 🎭 3-LLM Council, Skit, Chronicle & Follow-up Memory

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/en_2_dark.svg">
    <img alt="3-LLM Council, Skit, Chronicle and Follow-up Memory" src="docs/diagrams/en_2_light.svg">
  </picture>
</p>

---

## 🎬 Video Downloader & URL Reader

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/en_3_dark.svg">
    <img alt="Video Downloader and URL Reader" src="docs/diagrams/en_3_light.svg">
  </picture>
</p>

---

## ✨ Features & Commands

### ⚖️ Trials, Punishments & Dossiers

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/en_4_dark.svg">
    <img alt="Trials, Punishments and Dossiers" src="docs/diagrams/en_4_light.svg">
  </picture>
</p>

| Command | Aliases | Description |
| :--- | :--- | :--- |
| `/суд` *(reply)* | `/sud`, `/court` | Starts a trial with a generated charge, mugshot, archived quotes, and jury vote |
| `/стопсуд` | `/stopcourt` | Force-closes an active trial (one active trial per chat) |
| `/дело` | `/dossier` | Criminal dossier, convictions, balance, and signature quotes |
| `/паспорт` | `/passport` | Pillow-rendered chat citizen passport |
| `/связи` | `/враги`, `/ties` | Leaderboard of sworn rivals and top bounty hunters |
| `/помиловать` | `/pardon` | Early pardon removing active curse and restoring previous tag |

### 🔥 Content, Roasts, Games & Media

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/en_5_dark.svg">
    <img alt="Content, Roasts, Games and Media" src="docs/diagrams/en_5_light.svg">
  </picture>
</p>

| Command | Aliases | Description |
| :--- | :--- | :--- |
| `/цитата` | `/quote`, `/рандом` | Generates a quote card with saving to `/цитаты` and chat sticker pack |
| `/расшифруй` | `/текст`, `/voice` | Transcribes voice/video notes (up to 3 min) via Groq Whisper + judge roast |
| `/ссылка` | `/url`, `/tldr` | SSRF-safe article and `t.me` post summarizer with multi-part smooth reveal |
| `/tt` | `/tiktok`, `/reels`, `/shorts`, `/video` | Downloads TikTok, Instagram Reels, YouTube Shorts & X/Twitter videos (auto-deletes link in chat) |
| `/чтобыло` | `/хроника`, `/catchup` | "Chronicle of Madness" catch-up: characters, drama, best quote, and outcome |
| `/совет_ии` | `/ai_council`, `/консилиум_ии` | Queries OpenRouter + Gemini + Groq in parallel and synthesizes verdict + clash |
| `/сценка` | `/пьеса`, `/skit` | 5–6 line comedic parody play based on recent chat & user memories |
| `/переведи` | `/translate`, `/tr` | Adaptive slang/idiom translator for foreign posts and meme images |
| `/найди` | `/гугл`, `/web`, `/websearch` | Live web search with grounded LLM answer and source links |
| `/документ` | `/doc`, `/pdf`, `/yt`, `/youtube` | Breakdown of PDF, DOCX, TXT, code files, and YouTube transcripts |
| `/чтопропустил` | `/пропустил`, `/дайджест`, `/digest` | Clean structured catchup digest of missed messages (no roast) |
| `/запомни`, `/забудь` | `/remember`, `/forget` | Manual add/remove of facts in 2-tier long-term memory |
| `/выписка` | `/ledger`, `/транзакции` | Recent 15 point transactions from `economy_log` |
| `/помирить` | `/мир`, `/peace` | Peace treaty with 3 comedic terms and inline sign/reject buttons |
| `/шип` | `/ship` | Marriage certificate for two chat members (including marrying the bot) |
| `/пиздеж` | `/перевод`, `/bs` | BS-translator into plain human speech |
| `/полиграф` | `/polygraph` | Polygraph lie detector with lie percentage and card |
| `/справка` | `/spravka`, `/psycho` | Psychiatric discharge note |
| `/рожа`, `/разбор` | `/roast_ava`, `/roast_pic` | Avatar roast and photo/screenshot roast |
| `/фактчек` | `/factcheck`, `/пруф` | Web-grounded fact-check via Gemini Search |
| `/газета`, `/подстава`, `/допрос`, `/саммари` | `/news`, `/fake`, `/summary` | Chat newspaper, fake DM generator, blitz interrogation, and chat summary |
| `/дуэль`, `/рулетка`, `/ограбить`, `/дебаты` | `/duel`, `/roulette`, `/rob` | Mini-games and PvP for chat points (stopped via `/стопигры`) |

### 🛒 Economy & `/магазин`

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/en_6_dark.svg">
    <img alt="Economy and Shop" src="docs/diagrams/en_6_light.svg">
  </picture>
</p>

### 🛡 Admin & LLM Controls

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/en_7_dark.svg">
    <img alt="Admin and LLM Controls" src="docs/diagrams/en_7_light.svg">
  </picture>
</p>

| Command | Description |
| :--- | :--- |
| `/админка` | Sends chat/user control panel directly to the admin's DM |
| `/совет`, `/репорт`, `/состав` | Secret admin quorum voting in DM, silent reports, and admin permission audit |
| `/лимит`, `/таймаут`, `/тихо` | Per-user slowmode, configurable command cooldowns, and quiet hours |
| `/доброта`, `/память` | Bot kindness level (per chat or user) and view/edit long-term memory |
| `/разборка`, `/поиск`, `/неделя`, `/all` | Conflict breakdown, smart message search, weekly digest, and mention all |
| `/класс`, `/трейлер` | Pillow RPG character card (4 stats) and Netflix-style daily teaser |
| `/совместимость`, `/конституция`, `/доверие` | Pair compatibility (%), 6 unwritten chat laws & user trust score |
| `/модель`, `/сброскд` | Live primary LLM switching and cooldown reset without SSH |
| `/статус`, `/статус тест` | Compact dashboard: uptime, DB, LLM quality, RAG index, active models, and live ping |
| `/health` | `/диагностика`, `/diag` — DB, RAG, uptime, and per-model stats/cooldowns diagnostics |

---

## 📁 Project Structure

```text
tribunal_bot/
├── bot/
│   ├── main.py              # Entrypoint, routers, background workers (tags, RAG, TTL memory, backups/leavers)
│   ├── config.py            # .env configuration loader
│   ├── db.py                # SQLite (aiosqlite): messages, trials, persistent economy, RAG, deep memory, backups
│   ├── llm.py               # LLM orchestrator (ReAct, CoT, OpenRouter/Gemini/Groq), Vision, Whisper, Web/YT/Doc
│   ├── images.py            # Pillow card & sticker generators
│   ├── middleware.py        # Command cooldowns & anti-spam
│   └── handlers/
│       ├── assistant.py     # /найди, /документ, /yt, /чтопропустил, /health, /запомни, /забудь
│       ├── court.py         # /суд, /стопсуд, defense, jury voting, verdicts
│       ├── chaos.py         # Economy (DB perks, daily cap, /выписка), /магазин, /общак, PvP
│       ├── games.py         # /дилемма, /барабан, /дебаты & group games
│       ├── council.py       # /совет & /репорт in admin DMs
│       ├── fun.py           # /переведи, /помирить, /класс, /трейлер, /совместимость, /конституция, /доверие
│       └── roast.py         # Chatter (ReAct, CoT, media RAG), Vision/Whisper, /ссылка, /tt, /чтобыло, admin
├── tests/
│   └── test_core.py         # Unit tests for DB, cards, RAG, sanitizers, streaming, URL/video
├── .env.example
└── requirements.txt
```

---

---

## 🔒 Security & Privacy

- **Anti-SSRF for `/ссылка`**: `_is_public_http_url` resolves DNS/IP before fetching and blocks `private`, `loopback`, `link-local`, `reserved`, and `multicast` addresses; responses are capped at `200 KB` and `4.5s`.
- **RAG & Memory Isolation**: messages, `message_embeddings`, `user_memory`, `user_relations`, and `user_events` are strictly scoped by `chat_id`, while chat RAG is additionally scoped by the interlocutor's `user_id`.
- **Prompt-Injection & Hallucination Guards**: incoming messages pass through `_sanitize_user_input`, hallucinated `@mentions` in `/суд`, `/разборка`, and `/чтобыло` are stripped by `_sanitize_hallucinated_mentions`, and outputs are cleaned by `_sanitize_llm_reply`.
- **Secrets & Permissions**: tokens, API keys, and `ROOT_USER_IDS`/`ROOT_USERNAMES` live only in `.env` (git-ignored); sensitive admin panels (`/админка`, `/совет`, `/репорт`) run in admin DMs.

---

## ⚙️ `@BotFather` & Group Permissions

1. Disable Privacy Mode so the bot can read chat messages for context, RAG, wiretap, and auto video downloads:  
   `/mybots` → select bot → **Bot Settings** → **Group Privacy** → **Turn off**.
2. Grant administrator rights in the group: delete messages (needed for slowmode and auto-deleting TikTok/Reels/Shorts/X links), restrict members, manage member tags, and add admins (for `/настроить_админа`).

---

## 🚀 Quick Start

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
# System deps for 3-frame GIF Vision & social video downloads:
# sudo apt install ffmpeg yt-dlp
cp .env.example .env
# Fill in BOT_TOKEN and API keys in .env
python -m bot.main
```

<details>
<summary><b>VDS Deployment with systemd (Background Service)</b></summary>

Create `/etc/systemd/system/tribunal-bot.service`:

```ini
[Unit]
Description=Tribunal Telegram Bot
After=network.target

[Service]
Type=simple
WorkingDirectory=/opt/tribunal_bot
ExecStart=/opt/tribunal_bot/.venv/bin/python -m bot.main
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
```

Enable and tail logs:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now tribunal-bot
sudo journalctl -u tribunal-bot -f
```

</details>

### `.env` Environment Variables

| Variable | Purpose | Default |
| :--- | :--- | :--- |
| `BOT_TOKEN` | Telegram bot token from `@BotFather` | — |
| `OPENROUTER_API_KEY` | OpenRouter API key (primary provider + Vision) | — |
| `OPENROUTER_MODEL` | Primary OpenRouter model | `meta/muse-ember-1.1:free` |
| `GEMINI_API_KEY` | Google AI Studio key(s), comma-separated (rotation + RAG embeddings) | — |
| `GEMINI_MODEL` | Primary Gemini model | `gemini-3-flash-preview` |
| `GROQ_API_KEY` | Groq key(s), comma-separated (hedged fallback + Whisper) | — |
| `GROQ_MODEL` | Primary Groq model | `openai/gpt-oss-120b` |
| `ROOT_USER_IDS` / `ROOT_USERNAMES` | Optional comma-separated root users | — |
| `HTTPS_PROXY` | Optional HTTP proxy for Gemini | — |

### Running Tests

```bash
.venv/bin/pytest -v
```
