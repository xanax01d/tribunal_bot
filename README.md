<div align="center">

# ⚖️ ТРИБУНАЛ ЧАТА

**Дерзкий AI-бот-судья, медиа-комбайн и движок хаоса для дружеских Telegram-чатов**

[![Python](https://img.shields.io/badge/Python-3.12+-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![aiogram](https://img.shields.io/badge/aiogram-3.x-2CA5E0?style=for-the-badge&logo=telegram&logoColor=white)](https://docs.aiogram.dev/)
[![SQLite](https://img.shields.io/badge/SQLite-aiosqlite-003B57?style=for-the-badge&logo=sqlite&logoColor=white)](https://www.sqlite.org/)
[![LLM](https://img.shields.io/badge/LLM-OpenRouter%20%7C%20Gemini%20%7C%20Groq-8A2BE2?style=for-the-badge)](#архитектура-llm-пайплайна)
[![Pillow](https://img.shields.io/badge/Pillow-Cards%20%26%20Stickers-FF6F00?style=for-the-badge)](#контент-прожарка-игры-и-медиа)
[![Media](https://img.shields.io/badge/Media-ffmpeg%20%2B%20yt--dlp-E62117?style=for-the-badge)](#видео-загрузчик-и-ридер-ссылок)

**Язык / Language:** [🇷🇺 Русский](README.md) · [🇺🇸 English](README.en.md)

[Архитектура](#-архитектура-llm-пайплайна) · [Совет ИИ и память](#-совет-нейронок-сценка-хроника-и-событийная-память) · [Видео и ссылки](#-видео-загрузчик-и-ридер-ссылок) · [Команды](#-возможности-и-команды) · [Экономика](#-экономика-и-магазин) · [Админка](#-администрирование-и-управление-llm) · [Запуск](#-быстрый-старт)

</div>

---

> [!TIP]
> **Что под капотом:** мульти-провайдерный LLM-роутер (`OpenRouter` → `Gemini` → `Groq`) с параллельной hedge-гонкой за `3.5с`, локальный семантический RAG в SQLite (`256`-мерные эмбеддинги), 3-кадровый Vision для гифок/стикеров, расшифровка голосовых через Groq Whisper, авто-скачивание TikTok/Reels/Shorts/X и полноценная экономика с судами присяжных.

| 🧠 **Устойчивый AI-стек** | 🧬 **Память и локальный RAG** | 🎬 **Медиа-комбайн** | ⚖️ **Суд, игры и админка** |
| :--- | :--- | :--- | :--- |
| Hedged fallback в Groq (`3.5с`), error-aware роутинг (`429`/JSON/`5xx`), prompt caching, санитайзер и защита от инъекций | Факты `user_memory`, граф связей `user_relations`, словарь мемов `chat_glossary`, напоминания `user_events` и поиск по векторам | Авто-скачивание TikTok, Reels, Shorts и X с удалением ссылки, Vision для фото/гифок/стикеров, Whisper для голосовых и `/ссылка` | Суды с магшотами Pillow, экономика с `/общак` и `/магазин`, тайное голосование админов `/совет` и пульт `/админка` в ЛС |

---

## 🧠 Архитектура LLM-пайплайна

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/ru_1_dark.svg">
    <img alt="Архитектура LLM-пайплайна" src="docs/diagrams/ru_1_light.svg">
  </picture>
</p>

<details>
<summary><b>Подробный разбор AI-механизмов под капотом</b></summary>

- **Мульти-провайдерный оркестратор**: `OpenRouter` (`meta/muse-ember-1.1:free` по умолчанию) → `Gemini` (пул ключей с ротацией) → `Groq` (`openai/gpt-oss-120b`).
- **Hedged Parallel Fallback & Circuit Breaker**: если основной OpenRouter думает дольше `3.5с`, параллельно стартует запрос в быстрый Groq — побеждает первый валидный JSON; модели с `429` автоматически уходят на кулдаун (`15–60 мин`) с восстановлением после рестарта.
- **2-шаговый ReAct Tool-Use & Live Grounding**: при нехватке фактов LLM сама вызывает внутренние инструменты (`search_chat`, `search_user`, `get_dossier`, `web_search`), подтягивает живой веб-поиск, YouTube-субтитры и текст из PDF/DOCX/кода (с TTL-кэшем).
- **Разделение по сложности (`heavy` vs `chatter`) и CoT**: сложные вопросы, код и ссылки автоматически уходят на `heavy`-модели со скрытым Chain-of-Thought (`"thought"`) и динамическим бюджетом контекста.
- **Thread Disentanglement & RAG v2**: распутывание переплетённых веток чата по реплаям/таймингам; гибридный RAG (`gemini-embedding-001`) с окном диалога `±1`, `time-decay`, лексическим бустом, `coreference`-префиксом и индексацией распознанных картинок/стикеров/голосовых.
- **2-уровневая долгосрочная память**: горячий профиль (`user_memory`) + глубокий векторный архив фактов (`user_fact_archive`), разрешение противоречий по слотам, TTL-консолидация (`user_memory`, `user_relations`, `chat_glossary`), `/запомни` и `/забудь`, фоллоу-апы (`user_events`).
- **Подача, гигиена и Quota Guard**: анти-клише биграммный retry, фильтр fallback-заглушек, рендер Markdown-кода в Telegram `<pre><code>`, защита от выдуманных `@ников`, фоновый Quota Guard (уступка квоты живым ответам) и ночные `.db.gz` бэкапы + авто-сверка ливеров.

</details>

---

## 🎭 Совет нейронок, сценка, хроника и событийная память

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/ru_2_dark.svg">
    <img alt="Совет нейронок, сценка, хроника и событийная память" src="docs/diagrams/ru_2_light.svg">
  </picture>
</p>

---

## 🎬 Видео-загрузчик и ридер ссылок

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/ru_3_dark.svg">
    <img alt="Видео-загрузчик и ридер ссылок" src="docs/diagrams/ru_3_light.svg">
  </picture>
</p>

---

## ✨ Возможности и команды

### ⚖️ Суд, кары и досье

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/ru_4_dark.svg">
    <img alt="Суд, кары и досье" src="docs/diagrams/ru_4_light.svg">
  </picture>
</p>

| Команда | Алиасы | Что делает |
| :--- | :--- | :--- |
| `/суд` *(реплаем)* | `/sud`, `/court` | Заводит дело, рисует магшот за решёткой, подтягивает компромат и запускает голосование присяжных |
| `/стопсуд` | `/stopcourt` | Экстренно закрывает текущий/зависший суд (один активный суд на чат) |
| `/дело` | `/dossier` | Личное дело, судимости, баланс и коронные фразы участника |
| `/паспорт` | `/passport` | Паспорт гражданина чата (Pillow-карточка) |
| `/связи` | `/враги`, `/ties` | Рейтинг заклятых врагов и главных охотников по судам |
| `/помиловать` | `/pardon` | Досрочно снимает активную кару и возвращает прежний тег |

### 🔥 Контент, прожарка, игры и медиа

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/ru_5_dark.svg">
    <img alt="Контент, прожарка, игры и медиа" src="docs/diagrams/ru_5_light.svg">
  </picture>
</p>

| Команда | Алиасы | Что делает |
| :--- | :--- | :--- |
| `/цитата` | `/quote`, `/рандом` | Карточка «Цитаты великих людей» с сохранением в `/цитаты` и стикерпак чата |
| `/расшифруй` | `/текст`, `/voice` | Транскрибация голосовых/кружков/аудио до 3 мин через Groq Whisper + комментарий судьи |
| `/ссылка` | `/url`, `/tldr` | Безопасный пересказ статей и постов `t.me` по ссылке (длинные ответы режутся на части) |
| `/tt` | `/tiktok`, `/reels`, `/shorts`, `/видео` | Скачивание TikTok, Instagram Reels, YouTube Shorts и X/Twitter (плюс авто-удаление ссылки в чате) |
| `/чтобыло` | `/хроника`, `/catchup` | «Хроника безумия»: персонажи, замес, лучшая цитата и итог пропущенного |
| `/совет_ии` | `/ai_council`, `/консилиум_ии` | Параллельный опрос **OpenRouter + Gemini + Groq** с итоговым вердиктом и спором моделей |
| `/сценка` | `/пьеса`, `/skit` | Комедийная мини-пьеса на 5–6 реплик по ролям, характерам и памяти чата |
| `/переведи` | `/translate`, `/tr` | Адаптивный перевод иностранного текста, постов и мемов на картинках |
| `/найди` | `/гугл`, `/web`, `/websearch` | Живой веб-поиск с ответом от LLM и ссылками на источники |
| `/документ` | `/doc`, `/pdf`, `/yt`, `/youtube` | Разбор PDF, DOCX, TXT, кода и YouTube-роликов (субтитры) |
| `/чтопропустил` | `/пропустил`, `/дайджест`, `/digest` | Чистый структурированный дайджест пропущенного без стёба |
| `/запомни`, `/забудь` | `/remember`, `/forget` | Ручное добавление/удаление фактов в 2-уровневую долгосрочную память |
| `/выписка` | `/ledger`, `/транзакции` | Выписка последних 15 операций по счёту из `economy_log` |
| `/помирить` | `/мир`, `/peace` | Мирный договор с 3 условиями и кнопками подписания / отказа в `/суд` |
| `/шип` | `/ship` | Свадебный сертификат (можно жениться и на боте) |
| `/пиздеж` | `/перевод`, `/bs` | Переводчик с «пиздабольского» на человеческий |
| `/полиграф` | `/polygraph` | Детектор лжи с процентом вранья и карточкой |
| `/справка` | `/spravka`, `/psycho` | Выписка из дурки с диагнозом |
| `/рожа`, `/разбор` | `/roast_ava`, `/roast_pic` | Прожарка аватарки и разбор любого фото/скрина |
| `/фактчек` | `/factcheck`, `/пруф` | Проверка утверждения через Google Search grounding |
| `/газета`, `/подстава`, `/допрос`, `/саммари` | `/news`, `/fake`, `/summary` | Жёлтая газета, фейк-переписка, блиц-допрос и саммари чата |
| `/дуэль`, `/рулетка`, `/ограбить`, `/дебаты` | `/duel`, `/roulette`, `/rob` | Мини-игры и PvP за баллы (останавливаются через `/стопигры`) |

### 🛒 Экономика и `/магазин`

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/ru_6_dark.svg">
    <img alt="Экономика и магазин" src="docs/diagrams/ru_6_light.svg">
  </picture>
</p>

### 🛡 Администрирование и управление LLM

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/ru_7_dark.svg">
    <img alt="Администрирование и управление LLM" src="docs/diagrams/ru_7_light.svg">
  </picture>
</p>

| Команда | Что делает |
| :--- | :--- |
| `/админка` | Отправляет пульт управления чатом или конкретным юзером **в ЛС админу** |
| `/совет`, `/репорт`, `/состав` | Тайное голосование админов в ЛС, тихие жалобы и аудит прав админов |
| `/лимит`, `/таймаут`, `/тихо` | Персональный слоумод, настраиваемые таймауты команд и тихие часы чата |
| `/доброта`, `/память` | Уровень доброты бота (на чат или юзера) и просмотр/правка долгосрочной памяти |
| `/разборка`, `/поиск`, `/неделя`, `/all` | Разбор конфликта, умный поиск по сообщениям, недельная сводка и тег всех |
| `/класс`, `/трейлер` | RPG-карточка персонажа с 4 статами (Pillow) и тизер дня в стиле Netflix |
| `/совместимость`, `/конституция`, `/доверие` | Совместимость двоих (%), 6 законов чата и индекс доверия участника |
| `/модель`, `/сброскд` | Переключение основной LLM-модели на лету и сброс кулдаунов без SSH |
| `/статус`, `/статус тест` | Компактный дашборд: аптайм, БД, качество LLM, RAG-индекс, активные модели и живой пинг |
| `/health` | `/диагностика`, `/diag` — самодиагностика БД, RAG, аптайма и статистики/кулдаунов моделей |

---

## 📁 Структура проекта

```text
tribunal_bot/
├── bot/
│   ├── main.py              # Точка входа, роутеры, фоновые воркеры (теги, RAG, TTL-память, бэкапы/ливеры)
│   ├── config.py            # Конфигурация из .env
│   ├── db.py                # SQLite (aiosqlite): сообщения, суды, персистентная экономика, RAG, deep-память, бэкапы
│   ├── llm.py               # Оркестратор LLM (ReAct, CoT, OpenRouter/Gemini/Groq), Vision, Whisper, Web/YT/Doc
│   ├── images.py            # Генераторы Pillow-карточек и стикеров
│   ├── middleware.py        # Кулдауны команд и антиспам
│   └── handlers/
│       ├── assistant.py     # /найди, /документ, /yt, /чтопропустил, /health, /запомни, /забудь
│       ├── court.py         # /суд, /стопсуд, защита, голосование присяжных, приговоры
│       ├── chaos.py         # Экономика (перки в БД, дневной кап, /выписка), /магазин, /общак, PvP
│       ├── games.py         # /дилемма, /барабан, /дебаты и групповые игры
│       ├── council.py       # /совет и /репорт в ЛС админам
│       ├── fun.py           # /переведи, /помирить, /класс, /трейлер, /совместимость, /конституция, /доверие
│       └── roast.py         # Болталка (ReAct, CoT, медиа в RAG), Vision/Whisper, /ссылка, /tt, /чтобыло, админка
├── tests/
│   └── test_core.py         # Юнит-тесты БД, карточек, RAG, санитайзеров, стриминга, URL/видео
├── .env.example
└── requirements.txt
```

---

---

## 🔒 Безопасность и приватность

- **Anti-SSRF для `/ссылка`**: перед HTTP-запросом DNS/IP проверяются через `_is_public_http_url` — блокируются `private`, `loopback`, `link-local`, `reserved` и `multicast` адреса; чтение ограничено `200 КБ` и таймаутом `4.5с`.
- **Изоляция RAG и памяти**: сообщения, векторы `message_embeddings`, досье `user_memory`, граф `user_relations` и события `user_events` изолированы по `chat_id`, а RAG-поиск в болталке дополнительно ограничен `user_id` собеседника.
- **Защита от Prompt Injection и галлюцинаций**: входящие реплики фильтруются `_sanitize_user_input`, выдуманные `@упоминания` в `/суд`, `/разборка` и `/чтобыло` снимаются `_sanitize_hallucinated_mentions`, а ответ чистится `_sanitize_llm_reply`.
- **Секреты и права**: токены, API-ключи и `ROOT_USER_IDS`/`ROOT_USERNAMES` хранятся исключительно в `.env` (исключён через `.gitignore`); админ-пульты (`/админка`, `/совет`, `/репорт`) вынесены в ЛС.

---

## ⚙️ Настройка в `@BotFather` и права в группе

1. Отключи Privacy Mode, чтобы бот видел сообщения чата (для контекста, RAG, прослушки и авто-скачивания видео):  
   `/mybots` → выбери бота → **Bot Settings** → **Group Privacy** → **Turn off**.
2. Выдай боту права администратора в группе: удаление сообщений (нужно для слоумода и авто-удаления ссылок TikTok/Reels/Shorts/X), ограничение участников, управление тегами и добавление админов (для `/настроить_админа`).

---

## 🚀 Быстрый старт

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
# Системные зависимости для 3-кадрового Vision гифок и скачивания видео:
# sudo apt install ffmpeg yt-dlp
cp .env.example .env
# Заполни BOT_TOKEN и ключи API в .env
python -m bot.main
```

<details>
<summary><b>Деплой на VDS через systemd (автозапуск в фоне)</b></summary>

Создай `/etc/systemd/system/tribunal-bot.service`:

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

Запуск и просмотр логов:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now tribunal-bot
sudo journalctl -u tribunal-bot -f
```

</details>

### Переменные окружения `.env`

| Переменная | Назначение | По умолчанию |
| :--- | :--- | :--- |
| `BOT_TOKEN` | Токен Telegram-бота от `@BotFather` | — |
| `OPENROUTER_API_KEY` | Ключ OpenRouter (основной провайдер + Vision) | — |
| `OPENROUTER_MODEL` | Основная модель OpenRouter | `meta/muse-ember-1.1:free` |
| `GEMINI_API_KEY` | Ключ(и) Google AI Studio через запятую (ротация + RAG embeddings) | — |
| `GEMINI_MODEL` | Основная модель Gemini | `gemini-3-flash-preview` |
| `GROQ_API_KEY` | Ключ(и) Groq через запятую (hedged fallback + Whisper) | — |
| `GROQ_MODEL` | Основная модель Groq | `openai/gpt-oss-120b` |
| `ROOT_USER_IDS` / `ROOT_USERNAMES` | Опциональные root-пользователи через запятую | — |
| `HTTPS_PROXY` | Опциональный HTTP-прокси для Gemini | — |

### Запуск тестов

```bash
.venv/bin/pytest -v
```
