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

```mermaid
flowchart TD
    IN["Message / Ping / Reply"] --> CO["Request Coalescing (1.5s window, up to 6 msgs)"]
    CO --> BUD["Adaptive Context Budget (10 / 18 / 25 msgs)"]
    BUD --> CTX["Recent Context + Reply Thread (up to 8 deep)"]
    BUD --> MEM["user_memory + user_relations + chat_glossary"]
    BUD --> RAG["User-Scoped Hybrid RAG (Embeddings 256f + Keywords)"]
    BUD --> MM{"Reply to Media?"}
    MM -->|"Photo / GIF / Sticker"| VIS["Vision: 3-frame ffmpeg -> OpenRouter VL / Gemini"]
    MM -->|"Voice / Video Note"| WH["Groq Whisper (whisper-large-v3-turbo)"]
    MM -->|"Text"| GUARD["Prompt Caching + Injection Guard"]
    CTX --> GUARD
    MEM --> GUARD
    RAG --> GUARD
    VIS --> GUARD
    WH --> GUARD
    GUARD --> OR["OpenRouter (meta/muse-ember-1.1:free)"]
    OR -->|"> 3.5s (Hedged Race)"| GQ["Groq (openai/gpt-oss-120b)"]
    OR -->|"429 (Quota)"| GEM["Gemini (Key Rotation Pool)"]
    OR -->|"Invalid JSON"| GQ
    GEM -->|"Fallback"| GQ
    OR --> POST["Sanitizer + Truncation Guard + Anti-Echo + Critique"]
    GEM --> POST
    GQ --> POST
    POST --> OUT["Smooth Reveal in Telegram (0.28s) + SQLite Telemetry"]
```

<details>
<summary><b>Deep-dive into AI mechanisms</b></summary>

- **Multi-provider orchestration**: `OpenRouter` (`meta/muse-ember-1.1:free` default) → `Gemini` (rotating key pool) → `Groq` (`openai/gpt-oss-120b`).
- **Hedged Parallel Fallback**: if primary OpenRouter takes longer than `3.5s`, a parallel request is fired to fast Groq — first valid JSON wins.
- **Error-aware routing**: instant provider switch on `429` quota errors, direct jump to Groq (`json_object`) on malformed JSON, and fast retry on `5xx`/timeouts.
- **Task-based routing (`heavy` vs `chatter`)**: analytical tasks (`/суд`, `/разборка`, `/неделя`, `/чтобыло`, `/ссылка`, summaries) use `temperature=0.45` and stronger models; casual chat uses lively `0.75`.
- **Local Semantic + Keyword RAG**: `gemini-embedding-001` vectors (`256` floats stored in SQLite `BLOB`), background backfill worker, automatic orphan pruning, and strict `chat_id` + `user_id` isolation.
- **Event & Adaptive Memory**: instant background `user_memory` updates on key life events, `user_events` follow-up reminders (*"so how did the interview go?"*), memory consolidation/deduplication, active nicknames, and `Europe/Moscow` time-of-day context.
- **Style & Refinement**: tone adaptation per user, dynamic reply length, two-pass self-critique for `/суд` and `/разборка`, and smooth word-by-word progressive reveal in Telegram.
- **Safety & Hygiene**: prompt-injection filter, anti-ChatGPT/coding/homework guard, no 18+/RP/romance rule, hallucinated `@mention` guard, `finish_reason == length` continuation/trimming, output sanitizer, live emoji reactions, and persisted SQLite telemetry.

</details>

---

## 🎭 3-LLM Council, Skit, Chronicle & Follow-up Memory

```mermaid
flowchart LR
    Q["/совет_ии (question)"] --> PAR["Parallel Fan-out"]
    PAR --> M1["OpenRouter"]
    PAR --> M2["Gemini"]
    PAR --> M3["Groq"]
    M1 --> SYN["Synthesizer: Verdict + Disagreements"]
    M2 --> SYN
    M3 --> SYN

    CHAT["Chat Stream"] -->|"tomorrow / day after..."| EVT["user_events (Due Timer)"]
    EVT -->|"When Due"| PING["Natural Follow-up in Next Reply"]
    CHAT -->|"every 30 msgs"| GL["chat_glossary + Summary"]
    CHAT -->|"/сценка or /чтобыло"| OUT2["Skit / Chronicle by Display Names"]
```

---

## 🎬 Video Downloader & URL Reader

```mermaid
flowchart LR
    LNK["Link in Chat"] -->|"TikTok / Reels / Shorts / X"| DEL["Delete Original Link Message"]
    DEL --> YT["yt-dlp (MP4, up to 48 MB)"]
    YT --> VID["Send Video to Chat with Author Caption"]

    LNK -->|"/ссылка (url or reply)"| SSRF["Public IP Check (Anti-SSRF)"]
    SSRF --> FET["fetch_url_preview (Article or t.me?embed=1)"]
    FET --> SUM["summarize_url_content (heavy=True, temp=0.45)"]
    SUM --> SPL["Split by Paragraphs -> Smooth Multi-Part Reveal"]
```

---

## ✨ Features & Commands

### ⚖️ Trials, Punishments & Dossiers

```mermaid
flowchart LR
    CMD["/суд (reply)"] --> CHK{"Active trial?"}
    CHK -->|"Yes"| LOCK["Duplicate Lock (/стопсуд)"]
    CHK -->|"No"| LLM["analyze_court_case (heavy=True, temp=0.45)"]
    LLM --> MUG["Pillow: Mugshot with Avatar"]
    MUG --> DEF["Defense (25s) -> Jury Vote (45s)"]
    DEF --> V1["Wiretap / Parrot Curse"]
    DEF --> V2["Shame Tag -> Auto-Restore Timer"]
    DEF --> V3["Acquit / Bribe Roulette"]
```

| Command | Aliases | Description |
| :--- | :--- | :--- |
| `/суд` *(reply)* | `/sud`, `/court` | Starts a trial with a generated charge, mugshot, archived quotes, and jury vote |
| `/стопсуд` | `/stopcourt` | Force-closes an active trial (one active trial per chat) |
| `/дело` | `/dossier` | Criminal dossier, convictions, balance, and signature quotes |
| `/паспорт` | `/passport` | Pillow-rendered chat citizen passport |
| `/связи` | `/враги`, `/ties` | Leaderboard of sworn rivals and top bounty hunters |
| `/помиловать` | `/pardon` | Early pardon removing active curse and restoring previous tag |

### 🔥 Content, Roasts, Games & Media

```mermaid
flowchart LR
    TRIG["Command / Reply"] --> TXT["Text & Context -> LLM + Pillow Cards"]
    TRIG --> IMG["Photo / GIF / Sticker -> Vision (/рожа, /разбор, mention)"]
    TRIG --> AUD["Voice / Video Note -> Groq Whisper (/расшифруй, mention)"]
    TRIG --> WEB["Factual Claim -> Gemini Search (/фактчек)"]
    TXT --> OUT["Quote Cards / Newspaper / Passport / Skit / Duel"]
```

| Command | Aliases | Description |
| :--- | :--- | :--- |
| `/цитата` | `/quote`, `/рандом` | Generates a quote card with saving to `/цитаты` and chat sticker pack |
| `/расшифруй` | `/текст`, `/voice` | Transcribes voice/video notes (up to 3 min) via Groq Whisper + judge roast |
| `/ссылка` | `/url`, `/tldr` | SSRF-safe article and `t.me` post summarizer with multi-part smooth reveal |
| `/tt` | `/tiktok`, `/reels`, `/shorts`, `/video` | Downloads TikTok, Instagram Reels, YouTube Shorts & X/Twitter videos (auto-deletes link in chat) |
| `/чтобыло` | `/хроника`, `/catchup` | "Chronicle of Madness" catch-up: characters, drama, best quote, and outcome |
| `/совет_ии` | `/ai_council`, `/консилиум_ии` | Queries OpenRouter + Gemini + Groq in parallel and synthesizes verdict + clash |
| `/сценка` | `/пьеса`, `/skit` | 5–6 line comedic parody play based on recent chat & user memories |
| `/шип` | `/ship` | Marriage certificate for two chat members (including marrying the bot) |
| `/пиздеж` | `/перевод`, `/bs` | BS-translator into plain human speech |
| `/полиграф` | `/polygraph` | Polygraph lie detector with lie percentage and card |
| `/справка` | `/spravka`, `/psycho` | Psychiatric discharge note |
| `/рожа`, `/разбор` | `/roast_ava`, `/roast_pic` | Avatar roast and photo/screenshot roast |
| `/фактчек` | `/factcheck`, `/пруф` | Web-grounded fact-check via Gemini Search |
| `/газета`, `/подстава`, `/допрос`, `/саммари` | `/news`, `/fake`, `/summary` | Chat newspaper, fake DM generator, blitz interrogation, and chat summary |
| `/дуэль`, `/рулетка`, `/ограбить`, `/дебаты` | `/duel`, `/roulette`, `/rob` | Mini-games and PvP for chat points (stopped via `/стопигры`) |

### 🛒 Economy & `/магазин`

```mermaid
flowchart LR
    ACT["Chat Activity + Trials + Games"] --> BAL["User Balance"]
    BAL -->|"Buy Perks"| SHOP["/магазин (3 pages)"]
    BAL <-->|"Taxes, Raids, Deposits"| TR["/общак (Shared Treasury)"]
    SHOP --> P1["Defense (Immunity, Trap, Reverse Card, Judge Roof)"]
    SHOP --> P2["Boosts (Vote x3, Magnet x2, Double Sentence)"]
    SHOP --> P3["Attacks (Hex, Perk Theft, Black Mark)"]
```

### 🛡 Admin & LLM Controls

```mermaid
flowchart TD
    USR["Member: /репорт"] -->|"Silent Report to DM"| ADM["Admin DM"]
    ADMC["Admin: /админка"] --> ADM
    ADM -->|"Chat Settings"| MOD["/лимит, /таймаут, /тихо, /доброта"]
    ADM -->|"Secret Vote"| VOTE["/совет (ban / kick / mute / unmute by quorum)"]
    ADMC2["Admin in Chat"] --> ANALYT["/разборка, /поиск, /неделя, /состав"]
    ADMC2 --> LLMCTL["/модель, /сброскд, /статус тест"]
```

| Command | Description |
| :--- | :--- |
| `/админка` | Sends chat/user control panel directly to the admin's DM |
| `/совет`, `/репорт`, `/состав` | Secret admin quorum voting in DM, silent reports, and admin permission audit |
| `/лимит`, `/таймаут`, `/тихо` | Per-user slowmode, configurable command cooldowns, and quiet hours |
| `/доброта`, `/память` | Bot kindness level (per chat or user) and view/edit long-term memory |
| `/разборка`, `/поиск`, `/неделя`, `/all` | Conflict breakdown, smart message search, weekly digest, and mention all |
| `/модель`, `/сброскд` | Live primary LLM switching and cooldown reset without SSH |
| `/статус`, `/статус тест` | Compact dashboard: uptime, DB, LLM quality, RAG index, active models, and live ping |

---

## 📁 Project Structure

```text
tribunal_bot/
├── bot/
│   ├── main.py              # Entrypoint, routers, background workers (tags, DB pruning, RAG backfill)
│   ├── config.py            # .env configuration loader
│   ├── db.py                # SQLite (aiosqlite): messages, trials, economy, RAG vectors, memory, events
│   ├── llm.py               # LLM orchestrator (OpenRouter / Gemini / Groq), Vision, Whisper, RAG, URL reader
│   ├── images.py            # Pillow card & sticker generators
│   ├── middleware.py        # Command cooldowns & anti-spam
│   └── handlers/
│       ├── court.py         # /суд, /стопсуд, defense, jury voting, verdicts
│       ├── chaos.py         # Economy, /магазин, /общак, PvP commands, /таймаут, /доброта
│       ├── games.py         # /дилемма, /барабан, /дебаты & group games
│       ├── council.py       # /совет & /репорт in admin DMs
│       └── roast.py         # Chatter, coalescing, Vision/Whisper, /ссылка, /tt, /чтобыло, /совет_ии, /сценка
├── tests/
│   └── test_core.py         # Unit tests for DB, cards, RAG, sanitizers, streaming, URL/video
├── .env.example
└── requirements.txt
```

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
