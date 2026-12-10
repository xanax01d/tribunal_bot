# ⚖️ CHAT TRIBUNAL

> **Language / Язык:** [Русский](README.md) | [English](README.en.md)

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12+-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python" />
  <img src="https://img.shields.io/badge/aiogram-3.x-2CA5E0?style=for-the-badge&logo=telegram&logoColor=white" alt="aiogram 3" />
  <img src="https://img.shields.io/badge/SQLite-aiosqlite-003B57?style=for-the-badge&logo=sqlite&logoColor=white" alt="SQLite" />
  <img src="https://img.shields.io/badge/LLM-OpenRouter%20%7C%20Gemini%20%7C%20Groq-8A2BE2?style=for-the-badge" alt="LLM Stack" />
  <img src="https://img.shields.io/badge/Pillow-Images%20%26%20Stickers-FF6F00?style=for-the-badge" alt="Pillow" />
</p>

**A witty AI judge & chaos bot for friendly Telegram group chats.**  
Runs jury trials with mugshots, manages a chat economy with a shared treasury and perk shop, understands photos and voice/video notes in replies, remembers local chat lore, and replies in character on top of a resilient multi-provider LLM pipeline.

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

### Key AI Mechanisms
- **Multi-provider orchestration**: `OpenRouter` (`meta/muse-ember-1.1:free` default) → `Gemini` (rotating key pool) → `Groq` (`openai/gpt-oss-120b`).
- **Hedged Parallel Fallback**: if primary OpenRouter takes longer than `3.5s`, a parallel request is fired to fast Groq — first valid JSON wins.
- **Error-aware routing**: instant provider switch on `429` quota errors, direct jump to Groq (`json_object`) on malformed JSON, and fast retry on `5xx`/timeouts.
- **Task-based routing (`heavy` vs `chatter`)**: analytical tasks (`/суд`, `/разборка`, `/неделя`, `/чтобыло`, summaries) use `temperature=0.45` and stronger models; casual chat uses lively `0.75`.
- **Local Semantic + Keyword RAG**: `gemini-embedding-001` vectors (`256` floats stored in SQLite `BLOB`), background backfill worker, automatic orphan pruning, and strict `chat_id` + `user_id` isolation.
- **Long-term Memory & Chat Lore**:
  - `user_memory` — durable facts, habits, and running jokes per user;
  - `user_relations` — relationship graph (who banters/argues with whom);
  - `chat_glossary` — auto-extracted dictionary of local chat slang and memes;
  - `chat_rolling_summary` — rolling topic summary updated every 30 messages.
- **Event & Adaptive Memory**: instant background `user_memory` updates on key life events, `user_events` follow-up reminders (*"so how did the interview go?"*), memory consolidation/deduplication, active nicknames, and `Europe/Moscow` time-of-day context.
- **Style & Refinement**: tone adaptation per user, dynamic reply length, two-pass self-critique for `/суд` and `/разборка`, and smooth word-by-word progressive reveal in Telegram.
- **Safety & Hygiene**: prompt-injection filter, anti-ChatGPT/coding/homework guard, no 18+/RP/romance rule, hallucinated `@mention` guard, `finish_reason == length` continuation/trimming, output sanitizer, live emoji reactions, and persisted SQLite telemetry.

### 🎭 3-LLM Council, Skit, Chronicle & Follow-up Memory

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

## ✨ Features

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

| Command | Description |
| :--- | :--- |
| `/суд` *(reply)* | Starts a trial with a generated charge, mugshot, archived quotes, and jury vote (`Wiretap`, `Parrot`, `Shame Tag`, `Acquit`, `Bribe`) |
| `/стопсуд` | Force-closes an active trial (one active trial per chat) |
| `/дело`, `/паспорт` | Criminal dossier, convictions, balance, signature quotes, and chat passport |
| `/связи` | Leaderboard of sworn rivals and top bounty hunters |
| `/помиловать` | Early pardon removing active curse and restoring previous tag |

### 🎬 Video Downloader & URL Reader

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

### 🔥 Content, Roasts, Games & Media

```mermaid
flowchart LR
    TRIG["Command / Reply"] --> TXT["Text & Context -> LLM + Pillow Cards"]
    TRIG --> IMG["Photo / Avatar -> Vision (/рожа, /разбор)"]
    TRIG --> AUD["Voice / Video Note -> Groq Whisper (/расшифруй)"]
    TRIG --> WEB["Factual Claim -> Gemini Search (/фактчек)"]
    TXT --> OUT["Quote Cards / Newspaper / Fake DM / Duel"]
```

| Command | Description |
| :--- | :--- |
| `/цитата` | Generates a quote card with saving to `/цитаты` and chat sticker pack |
| `/расшифруй` | Transcribes voice/video notes (up to 3 min) via Groq Whisper + judge roast |
| `/шип` | Marriage certificate for two chat members (including marrying the bot) |
| `/пиздеж`, `/полиграф`, `/справка` | BS-translator, polygraph lie detector, and psychiatric note |
| `/рожа`, `/разбор`, `/фактчек` | Avatar roast, screenshot/photo roast, and web-grounded fact-check |
| `/газета`, `/подстава`, `/допрос`, `/саммари` | Chat newspaper, fake DM generator, blitz interrogation, and chat summary |
| `/чтобыло` *(or `/хроника`)* | "Chronicle of Madness" catch-up: characters, drama, best quote, and outcome |
| `/совет_ии` *(or `/ai_council`)* | Queries OpenRouter + Gemini + Groq in parallel and synthesizes verdict + clash |
| `/сценка` *(or `/пьеса`)* | 5–6 line comedic parody play based on recent chat & user memories |
| `/ссылка` *(or `/url`, `/tldr`)* | SSRF-safe article and `t.me` post summarizer with multi-part smooth reveal |
| `/tt` *(or `/reels`, `/shorts`, `/video`)* | Downloads TikTok, Instagram Reels, YouTube Shorts, and X/Twitter videos (also auto-triggers in chat and deletes the link) |
| `/дуэль`, `/рулетка`, `/ограбить`, `/дебаты`, etc. | Mini-games and PvP for chat points (stopped via `/стопигры`) |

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

Active members earn points in chat, and **`/магазин`** offers defense, farming/trial boost, and attack perks across 3 pages.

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
| `/статус`, `/статус тест` | Compact dashboard: uptime, DB, LLM quality, RAG index, models, and live ping |

---

## ⚙️ `@BotFather` & Group Permissions

1. Disable Privacy Mode so the bot can read chat messages for context, RAG, wiretap, and slowmode:  
   `/mybots` → select bot → **Bot Settings** → **Group Privacy** → **Turn off**.
2. Grant administrator rights in the group: delete messages, restrict members, manage member tags, and add admins (for permission re-sync via `/настроить_админа`).

---

## 🚀 Quick Start

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
# System deps for GIF Vision & video downloads: ffmpeg and yt-dlp
cp .env.example .env
# Fill in BOT_TOKEN and API keys in .env
python -m bot.main
```

### Main `.env` Variables
- `BOT_TOKEN` — Telegram bot token from `@BotFather`
- `OPENROUTER_API_KEY` / `OPENROUTER_MODEL` — primary LLM provider (default: `meta/muse-ember-1.1:free`)
- `GEMINI_API_KEY` / `GEMINI_MODEL` — Google AI Studio key(s) (comma-separated) + RAG embeddings
- `GROQ_API_KEY` / `GROQ_MODEL` — Groq key(s) (comma-separated) for fast hedged fallback & Whisper
- `ROOT_USER_IDS` / `ROOT_USERNAMES` — optional comma-separated root users
- `HTTPS_PROXY` — optional HTTP proxy for Gemini

### Running Tests

```bash
.venv/bin/pytest -v
```
