"""The 5-minute background check must leave the database asleep unless something is due."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import update

from commands import admin
from models import TrainingBan
from services import database_service as db


@pytest.fixture(autouse=True)
def _db(fresh_db):
    yield


def _no_database(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("the database was woken up")
    monkeypatch.setattr(db, "async_session", boom)


async def test_no_bans_means_no_database_after_the_first_look(monkeypatch):
    assert await db.pop_expired_trainingbans() == []        # first look reads the database once
    _no_database(monkeypatch)
    for _ in range(5):
        assert await db.pop_expired_trainingbans() == []    # then it stays asleep


async def test_a_ban_not_due_yet_doesnt_wake_the_database(monkeypatch):
    await db.trainingban_player("Bob", 1, "NCO", discord_id=5, hours=48)
    assert await db.pop_expired_trainingbans() == []
    _no_database(monkeypatch)
    assert await db.pop_expired_trainingbans() == []


async def test_an_expired_ban_is_still_lifted():
    await db.trainingban_player("Bob", 1, "NCO", discord_id=5, hours=1)
    assert await db.pop_expired_trainingbans() == []
    async with db.async_session() as s:
        await s.execute(update(TrainingBan).values(expires_at=datetime.now(timezone.utc) - timedelta(minutes=1)))
        await s.commit()
    db._next_ban_expiry = datetime.now(timezone.utc) - timedelta(minutes=1)   # what the clock would show by then
    assert [b.username for b in await db.pop_expired_trainingbans()] == ["bob"]


async def test_new_ban_is_noticed(monkeypatch):
    assert await db.pop_expired_trainingbans() == []        # cache: no bans
    await db.trainingban_player("Bob", 1, "NCO", discord_id=5, hours=1)
    assert db._next_ban_expiry == "unknown"                   # forgets, so it re-reads next time


async def test_auto_scan_list_is_read_once(monkeypatch):
    await admin.save_autoscans({"1": {"minutes": 20, "last": None}})
    admin.forget_cache()
    assert await admin.load_autoscans() == {"1": {"minutes": 20, "last": None}}

    async def boom(*a, **k):
        raise AssertionError("the database was woken up")

    monkeypatch.setattr(db, "get_setting", boom)
    for _ in range(3):
        assert await admin.load_autoscans() == {"1": {"minutes": 20, "last": None}}


async def test_quiet_when_no_auto_scans(monkeypatch):
    from types import SimpleNamespace
    await admin.load_autoscans()

    async def boom(*a, **k):
        raise AssertionError("the database was woken up")

    monkeypatch.setattr(db, "get_setting", boom)
    assert await admin.run_due_autoscans(SimpleNamespace(get_channel=lambda c: None)) == 0


async def test_a_full_database_switches_to_the_backup_and_still_starts(monkeypatch, tmp_path):
    import config
    real_create = db._create_tables
    main_engine, main_session = db.engine, db.async_session

    async def refuse_main(eng):
        if eng is main_engine:
            raise RuntimeError("Your account or project has exceeded the quota. Upgrade your plan to increase limits.")
        await real_create(eng)

    monkeypatch.setattr(db, "_create_tables", refuse_main)
    monkeypatch.setattr(config, "DATABASE_URL", "postgresql+asyncpg://u:p@neon/db")
    monkeypatch.setattr(config, "_DEFAULT_DB", f"sqlite+aiosqlite:///{tmp_path}/backup/bot.db")
    monkeypatch.setattr(config, "BACKUP_DB_NOTE", "")
    try:
        await db.init_db(attempts=2, wait=0)
        assert db.engine is not main_engine and (tmp_path / "backup" / "bot.db").exists()
        await db.set_setting("x", "1")                       # the bot works on the backup
        assert await db.get_setting("x") == "1"
        ok, note = config.storage_status()
        assert ok is False and "backup database" in note and "free plan has run out" in note
    finally:
        await db.engine.dispose()
        monkeypatch.setattr(db, "engine", main_engine)
        monkeypatch.setattr(db, "async_session", main_session)


async def test_a_broken_sqlite_file_still_stops_with_a_clear_message(monkeypatch):
    import config

    async def refuse(eng):
        raise RuntimeError("disk I/O error")

    monkeypatch.setattr(db, "_create_tables", refuse)
    monkeypatch.setattr(config, "DATABASE_URL", "sqlite+aiosqlite:///./data/bot.db")
    with pytest.raises(db.DatabaseUnavailable, match="disk I/O error"):
        await db.init_db(attempts=1, wait=0)
