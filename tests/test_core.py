"""Unit tests for DB, Pillow image generators, and LLM fallback behavior."""

from __future__ import annotations

import io
import time

import pytest
from PIL import Image

from bot.db import Database
from bot.images import (
    generate_book_cover,
    generate_breaking_news,
    generate_fake_dm_screenshot,
    generate_fine_ticket,
    generate_marriage_cert,
    generate_mugshot,
    generate_newspaper,
    generate_polygraph,
    generate_psych_note,
    generate_quote_card,
    generate_resume_card,
    generate_tarot_card,
    generate_tombstone,
)
from bot.llm import FALLBACK_TITLES, TribunalBrain, _as_text, mock_parrot_text
from bot.middleware import CooldownMiddleware


@pytest.mark.asyncio
async def test_db_messages_curses_and_cases(tmp_path) -> None:
    db_file = str(tmp_path / "test.db")
    db = Database(db_file, starting_points=100)
    await db.connect()
    try:
        await db.save_message(1, 10, "sanya", "Саня", "Да я завтра точно в зал пойду")
        await db.save_message(1, 20, "dima", "Дима", "Ага, как в прошлый раз")

        ctx = await db.get_recent_context(1, limit=10)
        assert len(ctx) == 2
        assert ctx[0]["username"] == "@sanya"

        u1_ctx = await db.get_user_context(1, 10, limit=10)
        assert len(u1_ctx) == 1
        assert u1_ctx[0]["username"] == "@sanya"

        ctx_day = await db.get_context_since(1, seconds_ago=86400, limit=50)
        assert len(ctx_day) == 2

        quotes = await db.get_user_old_quotes(1, 10, exclude_text="другое", limit=3)
        assert quotes == ["Да я завтра точно в зал пойду"]

        await db.set_curse(1, 10, "wiretap", minutes=10)
        assert await db.get_active_curse(1, 10) == "wiretap"

        # Expired curse should auto-clear.
        await db.conn.execute(
            "UPDATE users SET curse_until = ? WHERE chat_id = 1 AND user_id = 10",
            (time.time() - 5,),
        )
        await db.conn.commit()
        assert await db.get_active_curse(1, 10) is None

        case_id = await db.create_case(1, 20, 10, "@sanya", "СТ. 228", "Пиздёж")
        await db.cast_vote(case_id, 20, "wiretap")
        await db.cast_vote(case_id, 30, "wiretap")
        await db.cast_vote(case_id, 40, "parrot")
        await db.add_vote_boost(case_id, "wiretap", weight=2)
        counts = await db.get_vote_counts(case_id)
        assert counts == {"wiretap": 4, "parrot": 1}

        new_pts = await db.adjust_points(1, 10, -30)
        assert new_pts == 70

        # Temp title preserves original tag even if applied twice.
        await db.set_temp_title(1, 10, "Клоун чата", prev_tag="Олд", minutes=30)
        await db.set_temp_title(1, 10, "Главный пиздабол", prev_tag="Клоун чата", minutes=30)
        had, prev = await db.clear_title_and_get_prev(1, 10)
        assert had is True
        assert prev == "Олд"

        await db.add_promise(1, 10, "@sanya", "Завтра точно не пью")
        promises = await db.get_promises(1, limit=5)
        assert len(promises) == 1
        assert promises[0]["username"] == "@sanya"

        # Prune messages older than 24h while keeping recent ones.
        await db.conn.execute(
            "INSERT INTO messages (chat_id, user_id, username, text, created_at) VALUES (1, 10, '@sanya', 'старое', ?)",
            (time.time() - 90000,),
        )
        await db.conn.commit()
        deleted = await db.prune_old_messages(max_age_seconds=86400)
        assert deleted == 1
        assert len(await db.get_recent_context(1, limit=10)) == 2
    finally:
        await db.close()


def test_generate_mugshot_and_polygraph() -> None:
    # Create a small dummy avatar PNG.
    avatar = Image.new("RGB", (100, 100), color=(200, 120, 80))
    buf = io.BytesIO()
    avatar.save(buf, format="PNG")

    mugshot = generate_mugshot(
        avatar_bytes=buf.getvalue(),
        display_name="@sanya",
        case_id=42,
        article="СТ. 228: ПИЗДЁЖ В ОСОБО КРУПНЫХ",
    )
    img = Image.open(io.BytesIO(mugshot))
    assert img.size == (640, 720)

    # Also test without avatar bytes (initials fallback).
    mugshot_no_ava = generate_mugshot(None, "@dima", 7, "СТ. 404: СЛИВ")
    assert len(mugshot_no_ava) > 1000

    poly = generate_polygraph("@sanya", 94)
    poly_img = Image.open(io.BytesIO(poly))
    assert poly_img.size == (720, 420)

    quote_card = generate_quote_card(buf.getvalue(), "@sanya", "Я завтра точно не пью, пацаны")
    quote_img = Image.open(io.BytesIO(quote_card))
    assert quote_img.size == (820, 440)

    psych_card = generate_psych_note(
        buf.getvalue(),
        "@sanya",
        "Острая шизофазия",
        "Потрогать траву 2 раза в день",
    )
    psych_img = Image.open(io.BytesIO(psych_card))
    assert psych_img.size == (760, 520)

    news_card = generate_newspaper(
        buf.getvalue(),
        "@sanya",
        "ШОК: САНЯ ОПЯТЬ ПРОСПАЛ",
        "Весь чат ждал его 2 часа, но он так и не вышел из дома.",
        "Я уже в такси, пацаны",
    )
    assert Image.open(io.BytesIO(news_card)).size == (820, 560)

    cert_card = generate_marriage_cert(
        buf.getvalue(), "@sanya", buf.getvalue(), "@dima", "Ради одной шаурмы"
    )
    assert Image.open(io.BytesIO(cert_card)).size == (800, 540)

    dm_shot = generate_fake_dm_screenshot(
        buf.getvalue(),
        "@sanya",
        buf.getvalue(),
        "@dima",
        [(1, "брат не спишь?"), (2, "ну чё"), (1, "скинь сотку на таро")],
    )
    assert Image.open(io.BytesIO(dm_shot)).width == 760

    rip_card = generate_tombstone(
        buf.getvalue(), "@sanya", "Погиб в бою с будильником"
    )
    assert Image.open(io.BytesIO(rip_card)).size == (680, 740)

    hh_card = generate_resume_card(
        buf.getvalue(),
        "@sanya",
        "2 шаурмы",
        "5 лет проёба",
        "Сон до обеда, отмазки",
        "Проспал собеседование",
    )
    assert Image.open(io.BytesIO(hh_card)).size == (800, 540)

    news_tv = generate_breaking_news(
        buf.getvalue(), "@sanya", "Опять проспал пару", "Свидетели в шоке"
    )
    assert Image.open(io.BytesIO(news_tv)).size == (840, 480)

    tarot = generate_tarot_card(buf.getvalue(), "@sanya", "Перевёрнутый Доширак", True)
    assert Image.open(io.BytesIO(tarot)).size == (520, 760)

    book = generate_book_cover(buf.getvalue(), "@sanya", "1001 отмазка", "Бестселлер")
    assert Image.open(io.BytesIO(book)).size == (540, 780)

    fine = generate_fine_ticket("@sanya", "Превышение скорости пиздежа", 25)
    assert Image.open(io.BytesIO(fine)).size == (740, 460)


@pytest.mark.asyncio
async def test_llm_fallbacks_without_key() -> None:
    brain = TribunalBrain(api_key="")
    court_res = await brain.analyze_court_case(
        defendant_name="@sanya",
        target_text="Я ща выхожу через 5 минут",
        context_messages=[{"username": "@dima", "text": "Где ты бля"}],
        old_quotes=["Вчера тоже через 5 минут выходил"],
    )
    assert court_res.article
    assert "@sanya" in court_res.accusation

    bs = await brain.translate_bs("@sanya", "Я занят", [])
    assert isinstance(bs, str) and len(bs) > 5

    poly = await brain.analyze_polygraph("@sanya", "Клянусь, спал", [])
    assert 0 <= poly.lie_percent <= 100
    assert poly.verdict

    mocked = mock_parrot_text("я не виноват")
    assert any(ch in mocked for ch in ("🤡", "🦜", "💩"))
    assert all(len(t) <= 16 for t in FALLBACK_TITLES)

    formatted = _as_text(
        [{"nominations": "🏆 Золотой пиздабол", "winner": "@sanya", "reason": "За всё"}]
    )
    assert formatted == "🏆 Золотой пиздабол: @sanya — За всё"


def test_cooldown_middleware() -> None:
    mw = CooldownMiddleware(user_heavy_sec=10, user_light_sec=3, chat_wide_sec=15)
    ok, _ = mw.check_allowed(1, 10, "суд", now=100.0)
    assert ok is True
    ok2, left = mw.check_allowed(1, 10, "суд", now=102.0)
    assert ok2 is False and left > 0
    # Different user in same chat still hits chat-wide cooldown for /суд.
    ok3, _ = mw.check_allowed(1, 20, "суд", now=105.0)
    assert ok3 is False
    # After chat_wide_sec expires, allowed again.
    ok4, _ = mw.check_allowed(1, 20, "суд", now=116.0)
    assert ok4 is True


@pytest.mark.asyncio
async def test_breaking_news_uses_context_and_admin_tags(tmp_path) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from bot.handlers.court import _apply_chat_title, restore_chat_tag

    brain = TribunalBrain(api_key="")
    headline, ticker = await brain.generate_breaking_news_text(
        "@sanya",
        "последние события и переписка в чате",
        [{"username": "@sanya", "text": "Опять сервер упал на проде"}],
    )
    assert "@sanya" in headline
    assert "Опять сервер упал на проде" in ticker

    db = Database(str(tmp_path / "tags.db"), starting_points=100)
    await db.connect()
    try:
        # Admin appointed by owner (can_be_edited=False) -> uses set_chat_member_tag.
        bot = AsyncMock()
        bot.get_chat_member.return_value = SimpleNamespace(
            status="administrator", can_be_edited=False, custom_title=None, tag="Босс"
        )
        note = await _apply_chat_title(bot, db, 1, 10, "Клоун", 30)
        assert "поставлен в чат" in note
        bot.set_chat_member_tag.assert_awaited_once_with(chat_id=1, user_id=10, tag="Клоун")

        restored = await restore_chat_tag(bot, 1, 10, "Босс")
        assert restored is True
        assert bot.set_chat_member_tag.await_args_list[-1].kwargs == {
            "chat_id": 1,
            "user_id": 10,
            "tag": "Босс",
        }

        # Admin appointed by bot (can_be_edited=True) -> uses custom_title.
        bot2 = AsyncMock()
        bot2.get_chat_member.return_value = SimpleNamespace(
            status="administrator", can_be_edited=True, custom_title="Модер", tag=None
        )
        note2 = await _apply_chat_title(bot2, db, 1, 20, "Душнила", 30)
        assert "поставлен в чат" in note2
        bot2.set_chat_administrator_custom_title.assert_awaited_once_with(
            chat_id=1, user_id=20, custom_title="Душнила"
        )
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_saved_quotes_cache_and_sticker_png(tmp_path) -> None:
    from bot.images import quote_image_to_sticker_png

    avatar = Image.new("RGB", (100, 100), color=(90, 140, 200))
    buf = io.BytesIO()
    avatar.save(buf, format="PNG")
    card = generate_quote_card(buf.getvalue(), "@sanya", "Бэкапы для трусов")

    sticker_bytes = quote_image_to_sticker_png(card)
    st_img = Image.open(io.BytesIO(sticker_bytes))
    assert st_img.format == "PNG"
    assert max(st_img.size) == 512
    assert st_img.size[0] <= 512 and st_img.size[1] <= 512

    db = Database(str(tmp_path / "quotes.db"), starting_points=100)
    await db.connect()
    try:
        qid = await db.save_quote_cache(
            chat_id=-100123,
            author_id=10,
            author_name="@sanya",
            text="Бэкапы для трусов",
            file_id="AgACAgIAAxkBAAI",
            saved_by=20,
            is_saved=False,
        )
        assert await db.get_saved_quotes(-100123) == []

        found, already, _ = await db.mark_quote_saved(qid, saved_by=20)
        assert found is True and already is False
        saved = await db.get_saved_quotes(-100123, author_id=10)
        assert len(saved) == 1
        assert saved[0]["file_id"] == "AgACAgIAAxkBAAI"

        await db.upsert_sticker_pack(-100123, 1, "qm100123_by_testbot", 20, 1)
        pack = await db.get_latest_sticker_pack(-100123)
        assert pack is not None
        assert pack["pack_name"] == "qm100123_by_testbot"
        assert pack["sticker_count"] == 1

        texts = await db.get_user_saved_quote_texts(-100123, 10)
        assert texts == ["Бэкапы для трусов"]

        extras = await db.get_user_dossier_extras(-100123, 10)
        assert extras["saved_quotes_count"] == 1

        await db.delete_saved_quote(qid)
        assert await db.get_saved_quotes(-100123, author_id=10) == []
    finally:
        await db.close()

    from bot.handlers.court import _fetch_avatar_bytes
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    ava_bot = AsyncMock()
    ava_bot.get_user_profile_photos.return_value = SimpleNamespace(photos=[])
    assert await _fetch_avatar_bytes(ava_bot, 999999) is None


@pytest.mark.asyncio
async def test_passport_daily_and_bets(tmp_path) -> None:
    from bot.images import generate_passport_card

    avatar = Image.new("RGB", (100, 100), color=(70, 110, 160))
    buf = io.BytesIO()
    avatar.save(buf, format="PNG")
    passport = generate_passport_card(
        avatar_bytes=buf.getvalue(),
        display_name="@sanya",
        doc_number="0001-12345",
        title="Душнила",
        points=120,
        convictions=2,
        bs_caught=5,
        traits="Любит спорить в 3 ночи",
        quote="Я завтра точно в зал пойду",
    )
    assert Image.open(io.BytesIO(passport)).size == (820, 520)

    db = Database(str(tmp_path / "eco.db"), starting_points=10)
    await db.connect()
    try:
        await db.upsert_user(1, 10, "sanya", "Саня")
        # First daily claim with < 15 pts gets poverty bonus (+20) -> 40 + 20 = 60.
        ok, left, reward, streak, bal, pov = await db.claim_daily_bonus(1, 10, now=100000.0)
        assert ok is True and left == 0 and reward == 60 and streak == 1 and bal == 70 and pov == 20
        # Immediate second claim is blocked.
        ok2, left2, *_ = await db.claim_daily_bonus(1, 10, now=100500.0)
        assert ok2 is False and left2 > 0
        # Claim 25h later increments streak -> base 40 + 5 streak = 45.
        ok3, _, reward3, streak3, _, pov3 = await db.claim_daily_bonus(1, 10, now=100000.0 + 25 * 3600)
        assert ok3 is True and streak3 == 2 and reward3 == 45 and pov3 == 0

        bet_id = await db.create_bet(1, 10, "@sanya", "Успеет ли кент?")
        assert (await db.place_bet_wager(bet_id, 10, "@sanya", "yes", 25))[0] is True
        # Switching sides is forbidden.
        assert (await db.place_bet_wager(bet_id, 10, "@sanya", "no", 10))[0] is False
        assert (await db.place_bet_wager(bet_id, 20, "@dima", "no", 25))[0] is True
        wagers = await db.get_bet_wagers(bet_id)
        assert len(wagers) == 2
        await db.close_bet(bet_id, "won_yes")
        bet = await db.get_bet(bet_id)
        assert bet is not None and bet["status"] == "won_yes"

        assert await db.get_treasury(1) == 100
        assert await db.adjust_treasury(1, 55) == 155
        assert await db.adjust_treasury(1, -500) == 0

        await db.adjust_points(1, 10, 500)
        unlocked, locked = await db.get_user_achievements(1, 10)
        assert any("Олигарх" in t for t, _ in unlocked)
        assert len(unlocked) + len(locked) == 10

        assert await db.is_auto_reply_enabled(1) is False
        await db.set_auto_reply(1, True)
        assert await db.is_auto_reply_enabled(1) is True

        assert await db.get_reverse_cards(1, 10) == 0
        assert await db.add_reverse_card(1, 10, 1) == 1
        assert await db.consume_reverse_card(1, 10) is True
        assert await db.consume_reverse_card(1, 10) is False

        assert await db.is_user_ignored(1, 10) is False
        await db.set_user_ignored(1, 10, True)
        assert await db.is_user_ignored(1, 10) is True
        assert "@sanya" in await db.get_ignored_users(1)
        await db.set_user_ignored(1, 10, False)
        assert await db.is_user_ignored(1, 10) is False

        await db.set_curse(1, 10, "wiretap", minutes=10)
        await db.set_temp_title(1, 10, "Клоун", prev_tag="Олд", minutes=10)
        punished = await db.get_punished_users(1)
        assert len(punished) == 1 and punished[0]["curse"] == "wiretap"
        cleared, to_restore = await db.amnesty_chat(1)
        assert cleared == 1 and to_restore == [(10, "Олд")]
        assert await db.get_punished_users(1) == []

        bid = await db.create_bounty(1, 20, "@dima", 75, 10)
        assert bid > 0 and len(await db.get_open_bounties(1)) == 1
        claimed = await db.claim_bounty(1, 20, 10)
        assert claimed is not None and claimed["reward"] == 75
        assert await db.claim_bounty(1, 20, 10) is None
    finally:
        await db.close()

    brain = TribunalBrain(api_key="")
    fanfic = await brain.generate_fanfic([{"username": "@sanya", "text": "Где пиво?"}])
    assert len(fanfic) > 20
    pic_roast = await brain.roast_photo("@sanya", buf.getvalue(), "чек", "", [])
    assert "@sanya" in pic_roast

    chat_reply = await brain.reply_in_chat("@sanya", "ты тут?", [], [])
    assert "@sanya" in chat_reply

    fc_verdict, fc_expl = await brain.fact_check("Земля плоская", "@sanya", [])
    assert fc_verdict in ("ПРАВДА", "ПИЗДЁЖ", "ЧАСТИЧНО", "СПОРНО")
    assert len(fc_expl) > 10

    bait = await brain.generate_provocation([])
    assert len(bait) > 15

    qs = await brain.generate_interrogation_questions("@sanya", [], [])
    assert len(qs) == 3
    verdict = await brain.generate_interrogation_verdict("@sanya", list(zip(qs, ["да", "нет", "хз"])))
    assert "@sanya" in verdict

    intel = await brain.generate_intel_report("Тест-чат", [{"username": "@sanya", "text": "ку"}])
    assert "Тест-чат" in intel

    from types import SimpleNamespace
    from bot import config
    orig_ids, orig_names = set(config.ROOT_USER_IDS), set(config.ROOT_USERNAMES)
    config.ROOT_USER_IDS.clear()
    config.ROOT_USER_IDS.add(999001)
    config.ROOT_USERNAMES.clear()
    config.ROOT_USERNAMES.add("test_root")
    try:
        assert config.is_root_user(SimpleNamespace(id=999001, username="other")) is True
        assert config.is_root_user(SimpleNamespace(id=123, username="test_root")) is True
        assert config.is_root_user(SimpleNamespace(id=123, username="random")) is False
    finally:
        config.ROOT_USER_IDS.clear()
        config.ROOT_USER_IDS.update(orig_ids)
        config.ROOT_USERNAMES.clear()
        config.ROOT_USERNAMES.update(orig_names)

    rep = brain.get_status_report()
    assert rep["uptime_sec"] >= 0
    assert "stats" in rep

    from bot.handlers import chaos, court, games, roast
    assert chaos.router and court.router and games.router and roast.router


@pytest.mark.asyncio
async def test_promote_full_admin(tmp_path) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from bot.handlers.roast import _promote_full_admin

    db = Database(str(tmp_path / "admin_perms.db"), starting_points=100)
    await db.connect()
    try:
        bot_admin = SimpleNamespace(
            status="administrator",
            can_promote_members=True,
            can_manage_chat=True,
            can_delete_messages=True,
            can_pin_messages=True,
            can_manage_tags=True,
            can_post_messages=None,
        )

        # 1) Admin with can_be_edited=False -> snapshots their exact permissions.
        bot = AsyncMock()
        bot.me.return_value = SimpleNamespace(id=999)
        old_admin = SimpleNamespace(
            status="administrator",
            can_be_edited=False,
            is_anonymous=False,
            custom_title="Модер",
            can_manage_chat=True,
            can_delete_messages=True,
            can_pin_messages=True,
            can_promote_members=False,
            can_manage_tags=False,
        )
        bot.get_chat_member.side_effect = [bot_admin, old_admin]
        ok, msg = await _promote_full_admin(bot, db, -1001, 43)
        assert ok is False
        assert "Сохранил прежние права" in msg
        bot.promote_chat_member.assert_not_called()

        # 2) After demotion (status="member") -> restores ONLY what they had + title.
        bot2 = AsyncMock()
        bot2.me.return_value = SimpleNamespace(id=999)
        bot2.get_chat_member.side_effect = [bot_admin, SimpleNamespace(status="member")]
        ok2, msg2 = await _promote_full_admin(bot2, db, -1001, 43)
        assert ok2 is True
        assert "ровно прежние права" in msg2
        bot2.promote_chat_member.assert_awaited_once_with(
            chat_id=-1001,
            user_id=43,
            is_anonymous=False,
            can_manage_chat=True,
            can_delete_messages=True,
            can_pin_messages=True,
        )
        bot2.set_chat_administrator_custom_title.assert_awaited_once_with(
            chat_id=-1001, user_id=43, custom_title="Модер"
        )

        # 3) Unknown member without force_all -> does not grant all rights.
        bot3 = AsyncMock()
        bot3.me.return_value = SimpleNamespace(id=999)
        bot3.get_chat_member.side_effect = [bot_admin, SimpleNamespace(status="member")]
        ok3, msg3 = await _promote_full_admin(bot3, db, -1001, 99, force_all=False)
        assert ok3 is False
        assert "не найдены" in msg3
        bot3.promote_chat_member.assert_not_called()

        # 4) Unknown member with force_all=True -> grants all bot's permissions.
        bot4 = AsyncMock()
        bot4.me.return_value = SimpleNamespace(id=999)
        bot4.get_chat_member.side_effect = [bot_admin, SimpleNamespace(status="member")]
        ok4, _ = await _promote_full_admin(bot4, db, -1001, 99, force_all=True)
        assert ok4 is True
        bot4.promote_chat_member.assert_awaited_once_with(
            chat_id=-1001,
            user_id=99,
            is_anonymous=False,
            can_manage_chat=True,
            can_delete_messages=True,
            can_promote_members=True,
            can_pin_messages=True,
            can_manage_tags=True,
        )
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_shame_poster_and_summary(tmp_path) -> None:
    from bot.images import generate_shame_poster

    db = Database(str(tmp_path / "shame.db"), starting_points=100)
    await db.connect()
    try:
        await db.upsert_user(-1001, 1, "vanya", "Ваня")
        await db.upsert_user(-1001, 2, "petya", "Петя")
        await db.add_conviction(-1001, 1, "205", -10)
        await db.conn.execute("UPDATE users SET bs_caught = 1 WHERE chat_id = -1001 AND user_id = 2")
        await db.conn.commit()
        await db.save_message(-1001, 101, 1, "vanya", "привет")
        await db.adjust_points(-1001, 2, -80)
        await db.save_quote_cache(-1001, 1, "@vanya", "Бэкапы для трусов", "f1", saved_by=2, is_saved=True)

        summary = await db.get_shame_summary(-1001)
        assert summary["criminal"] == ("@vanya", 1)
        assert summary["liar"] == ("@petya", 1)
        assert summary["broke"] == ("@petya", 20)
        assert summary["quote"] == ("@vanya", "Бэкапы для трусов")

        png = generate_shame_poster("Тестовый чат", summary)
        img = Image.open(io.BytesIO(png))
        assert img.format == "PNG"
        assert img.size == (900, 840)
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_council_and_reports(tmp_path) -> None:
    db = Database(str(tmp_path / "council.db"), starting_points=100)
    await db.connect()
    try:
        pid = await db.create_council_proposal(
            chat_id=-1001,
            chat_title="Тест",
            initiator_id=1,
            initiator_name="@admin1",
            target_id=9,
            target_name="@troll",
            action="mute",
            reason="достал",
            quorum=2,
            total_admins=3,
        )
        ok1, y1, n1 = await db.cast_council_vote(pid, 1, "yes")
        assert (ok1, y1, n1) == (True, 1, 0)
        # Double vote by same admin is ignored.
        ok_dup, y_dup, n_dup = await db.cast_council_vote(pid, 1, "no")
        assert (ok_dup, y_dup, n_dup) == (False, 1, 0)
        ok2, y2, n2 = await db.cast_council_vote(pid, 2, "yes")
        assert (ok2, y2, n2) == (True, 2, 0)

        rid = await db.create_report(
            chat_id=-1001,
            chat_title="Тест",
            reporter_id=5,
            reporter_name="@user5",
            target_id=9,
            target_name="@troll",
            target_msg_id=555,
            snippet="спам",
            reason="достал",
        )
        assert await db.mark_report_handled(rid, "@admin1") is True
        assert await db.mark_report_handled(rid, "@admin2") is False
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_staff_audit_and_user_slowmode(tmp_path) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from bot.handlers.roast import _build_staff_audit, _parse_duration_sec

    assert _parse_duration_sec("30с") == 30
    assert _parse_duration_sec("2м") == 120
    assert _parse_duration_sec("выкл") == 0

    db = Database(str(tmp_path / "slow.db"), starting_points=100)
    await db.connect()
    try:
        await db.set_user_slowmode(-1001, 42, 45, 1)
        assert await db.get_user_slowmode(-1001, 42) == 45
        await db.set_user_slowmode(-1001, 42, 0, 1)
        assert await db.get_user_slowmode(-1001, 42) == 0

        await db.save_message(-1001, 10, 1, "owner", "привет")
        bot = AsyncMock()
        bot.get_chat_administrators.return_value = [
            SimpleNamespace(
                status="creator",
                user=SimpleNamespace(id=1, username="owner", full_name="Owner", is_bot=False),
            ),
            SimpleNamespace(
                status="administrator",
                can_be_edited=True,
                custom_title="Модер",
                can_delete_messages=True,
                can_manage_tags=True,
                user=SimpleNamespace(id=2, username="mod", full_name="Mod", is_bot=False),
            ),
        ]
        audit = await _build_staff_audit(bot, db, -1001)
        assert "@owner" in audit
        assert "@mod" in audit
        assert "теги работают" in audit
    finally:
        await db.close()


def test_new_shop_items() -> None:
    from bot.handlers.chaos import consume_rob_trap, grant_rob_trap, has_rob_trap
    from bot.handlers.court import consume_vote_x3, grant_vote_x3, has_vote_x3

    grant_rob_trap(-1001, 77, minutes=60)
    assert has_rob_trap(-1001, 77) > 0
    assert consume_rob_trap(-1001, 77) is True
    assert consume_rob_trap(-1001, 77) is False

    assert grant_vote_x3(-1001, 88) == 1
    assert has_vote_x3(-1001, 88) == 1
    assert consume_vote_x3(-1001, 88) is True
    assert has_vote_x3(-1001, 88) == 0
    assert consume_vote_x3(-1001, 88) is False


@pytest.mark.asyncio
async def test_barrel_roof_dismiss_and_clean(tmp_path) -> None:
    from bot.handlers.chaos import grant_judge_roof, has_judge_roof

    grant_judge_roof(-1001, 55, minutes=60)
    assert has_judge_roof(-1001, 55) > 0

    db = Database(str(tmp_path / "vip_shop.db"), starting_points=100)
    await db.connect()
    try:
        await db.upsert_user(-1001, 55, "rich", "Rich")
        await db.add_conviction(-1001, 55, "205", -10)
        prof = await db.get_user_profile(-1001, 55)
        assert prof and prof.convictions == 1
        await db.clear_convictions(-1001, 55)
        prof2 = await db.get_user_profile(-1001, 55)
        assert prof2 and prof2.convictions == 0

        cid = await db.create_case(-1001, 1, 55, "@rich", "СТ. 1", "обвинение")
        oc = await db.get_open_case_for_defendant(-1001, 55)
        assert oc is not None and oc.case_id == cid
        await db.close_case(cid, "dismissed")
        assert await db.get_open_case_for_defendant(-1001, 55) is None
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_magnet_acquit3_and_gift(tmp_path) -> None:
    from bot.handlers.chaos import grant_points_magnet, has_points_magnet

    grant_points_magnet(-1001, 11, minutes=30)
    assert has_points_magnet(-1001, 11) > 0

    db = Database(str(tmp_path / "acquit3.db"), starting_points=100)
    await db.connect()
    try:
        cid = await db.create_case(-1001, 1, 11, "@def", "СТ. 2", "обвинение")
        await db.add_vote_boost(cid, "acquit", weight=3)
        counts = await db.get_vote_counts(cid)
        assert counts.get("acquit") == 3
    finally:
        await db.close()


def test_stealperk_mark_and_doubleverdict() -> None:
    from bot.handlers.chaos import grant_black_mark, has_black_mark
    from bot.handlers.court import (
        consume_double_verdict,
        grant_double_verdict,
        has_double_verdict,
    )

    grant_black_mark(-1001, 21, minutes=30)
    assert has_black_mark(-1001, 21) > 0

    assert grant_double_verdict(-1001, 22) == 1
    assert has_double_verdict(-1001, 22) == 1
    assert consume_double_verdict(-1001, 22) is True
    assert has_double_verdict(-1001, 22) == 0
    assert consume_double_verdict(-1001, 22) is False


def test_sticker_quote_card() -> None:
    st_img = Image.new("RGBA", (200, 200), color=(220, 80, 60, 255))
    st_buf = io.BytesIO()
    st_img.save(st_buf, format="WEBP")
    card = generate_quote_card(None, "@vanya", "[стикер]", sticker_bytes=st_buf.getvalue())
    out = Image.open(io.BytesIO(card))
    assert out.format == "PNG"
    assert out.size == (820, 440)


@pytest.mark.asyncio
async def test_rivalries_summary(tmp_path) -> None:
    db = Database(str(tmp_path / "rivals.db"), starting_points=100)
    await db.connect()
    try:
        await db.upsert_user(-1001, 1, "vanya", "Ваня")
        await db.upsert_user(-1001, 2, "petya", "Петя")
        await db.create_case(-1001, 1, 2, "@petya", "СТ. 1", "обвинение")
        await db.create_case(-1001, 1, 2, "@petya", "СТ. 2", "обвинение")
        await db.create_bounty(-1001, 2, "@petya", 50, 1)

        data = await db.get_chat_rivalries(-1001)
        assert data["rivalries"] == [("@vanya", "@petya", 3)]
        assert data["hunters"] == [("@vanya", 3)]
        assert data["victims"] == [("@petya", 3)]
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_claim_quote_sticker_prevents_duplicates(tmp_path) -> None:
    db = Database(str(tmp_path / "stick_dedup.db"), starting_points=100)
    await db.connect()
    try:
        q1 = await db.save_quote_cache(-1001, 1, "@vanya", "Одна и та же фраза", "f1", saved_by=2, is_saved=False)
        q2 = await db.save_quote_cache(-1001, 1, "@vanya", "Одна и та же фраза", "f2", saved_by=3, is_saved=False)

        assert await db.try_claim_quote_sticker(q1) is True
        # Second click on q1 or another quote with identical text/author is blocked.
        assert await db.try_claim_quote_sticker(q1) is False
        assert await db.try_claim_quote_sticker(q2) is False

        await db.unclaim_quote_sticker(q1)
        assert await db.try_claim_quote_sticker(q2) is True
    finally:
        await db.close()


def test_openrouter_chain() -> None:
    brain = TribunalBrain(
        api_key="",
        openrouter_api_key="sk-or-test",
    )
    chain = brain._openrouter_chain()
    assert chain[-1] == "qwen/qwen3.7-flash"
    assert all(m.endswith(":free") for m in chain[:-1])
    rep = brain.get_status_report()
    assert rep["openrouter_configured"] is True
    assert rep["openrouter_models"] == chain

    brain_groq = TribunalBrain(api_key="g1, g2, g3", groq_api_key="k1, k2, k3")
    assert brain_groq.api_keys == ["g1", "g2", "g3"]
    assert brain_groq.get_status_report()["gemini_keys_count"] == 3
    assert brain_groq.groq_api_keys == ["k1", "k2", "k3"]
    assert brain_groq.get_status_report()["groq_keys_count"] == 3

    from types import SimpleNamespace
    from bot.config import is_ignored_chat
    assert is_ignored_chat(SimpleNamespace(id=-1001, title="Кабардинцы")) is True
    assert is_ignored_chat(SimpleNamespace(id=-1002, title="Другой чат")) is False

    brain_groq._record_err("gemini-3-flash-preview", "HTTP 429 rate limit")
    assert brain_groq._is_cooled_down("gemini-3-flash-preview") is True
    brain_groq._record_ok("gemini-3-flash-preview")
    assert brain_groq._is_cooled_down("gemini-3-flash-preview") is False

    from bot.handlers.roast import _extract_mentions
    assert _extract_mentions("/шип @whythefuckdidicomebot_bot @vanya") == [
        "whythefuckdidicomebot_bot",
        "vanya",
    ]


@pytest.mark.asyncio
async def test_voice_roast_fallback() -> None:
    brain = TribunalBrain(api_key="", groq_api_key="", openrouter_api_key="")
    res = await brain.roast_voice_transcript("@vanya", "ну короче я опоздаю на полчаса")
    assert len(res) > 10
