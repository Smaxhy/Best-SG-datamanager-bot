"""
Async database service — duplicate detection, DM stats, scan history.

Uses SQLAlchemy 2.0 async with aiosqlite (dev) or asyncpg (prod).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import config
from models import Base, ProcessedLog, DataManagerStats, ScanHistory, CommandLog, RankLock, TrainingBan, LogEntry, Setting

logger = logging.getLogger("bot.database")

def _engine_kwargs(url: str) -> dict:
    kwargs = {
        "echo": False,
        "pool_recycle": 300,      # recycle connections every 5 min
        "pool_pre_ping": True,    # test connection before using it
    }
    parsed = make_url(url)
    # In-memory SQLite uses a single shared connection (StaticPool),
    # which rejects pool sizing arguments.
    in_memory_sqlite = parsed.get_backend_name() == "sqlite" and parsed.database in (None, "", ":memory:")
    if not in_memory_sqlite:
        kwargs["pool_size"] = 5
        kwargs["max_overflow"] = 5
    return kwargs


engine = create_async_engine(config.DATABASE_URL, **_engine_kwargs(config.DATABASE_URL))
async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


class DatabaseUnavailable(RuntimeError):
    pass


async def _create_tables(eng) -> None:
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def init_db(attempts: int = 3, wait: float = 10) -> None:
    """
    Create tables if they don't exist. If the main database (DATABASE_URL)
    refuses — e.g. a free Postgres plan that ran out of quota — the bot
    switches to its own SQLite file (on the Railway volume if there is one)
    so it still starts, and says so loudly in the log and in /sheetcheck.
    """
    import asyncio
    last = None
    for attempt in range(1, attempts + 1):
        try:
            await _create_tables(engine)
            logger.info("Database tables initialised.")
            return
        except Exception as exc:
            last = exc
            logger.error("Can't reach the database (try %d of %d): %s", attempt, attempts, exc)
            if attempt < attempts:
                await asyncio.sleep(wait)
    reason = str(getattr(last, "orig", None) or last)
    if config.DATABASE_URL.startswith("sqlite"):
        raise DatabaseUnavailable(f"The bot can't start: its database file can't be opened: {reason}") from last
    await _use_backup_database(reason)


async def _use_backup_database(reason: str) -> None:
    """Switch every database call to the bot's own SQLite file."""
    import os
    global engine, async_session
    url = config._DEFAULT_DB
    path = make_url(url).database
    if path and os.path.dirname(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
    backup = create_async_engine(url, **_engine_kwargs(url))
    try:
        await _create_tables(backup)
    except Exception as exc:
        raise DatabaseUnavailable(f"The main database refused ({reason}) and the backup file failed too: {exc}") \
            from exc
    engine = backup
    async_session = async_sessionmaker(backup, class_=AsyncSession, expire_on_commit=False)
    hint = " (its free plan has run out — it resets monthly)" if "quota" in reason.lower() else ""
    config.DATABASE_URL = url
    config.BACKUP_DB_NOTE = (f"⚠️ Running on the bot's backup database: the main database refused{hint}: {reason}. "
                             "Rank locks, training bans, settings and the leaderboard start fresh until the main "
                             "database works again. ✅ ticks still stop logs being counted twice.")
    logger.error("%s", config.BACKUP_DB_NOTE)


# ── Duplicate detection ──────────────────────────────────────────────

async def is_already_processed(message_id: int) -> bool:
    async with async_session() as session:
        stmt = select(ProcessedLog.id).where(ProcessedLog.discord_message_id == message_id)
        result = await session.execute(stmt)
        return result.scalar() is not None


async def record_processed_log(
    *,
    message_id: int,
    channel_id: int,
    dm_id: int,
    dm_name: str,
    username: str,
    lore_name: str | None,
    ep: int,
    tp: int,
    mp: int,
    detachment: str | None,
    status: str = "success",
    error_detail: str | None = None,
) -> None:
    async with async_session() as session:
        log = ProcessedLog(
            discord_message_id=message_id,
            discord_channel_id=channel_id,
            data_manager_id=dm_id,
            data_manager_name=dm_name,
            username=username,
            lore_name=lore_name,
            ep_change=ep,
            tp_change=tp,
            mp_change=mp,
            detachment=detachment,
            status=status,
            error_detail=error_detail,
        )
        session.add(log)
        await session.commit()


# ── Per-player log entries ───────────────────────────────────────────

async def entry_status(message_id: int, player_key: str) -> str | None:
    """
    How this player's part of this message was handled before: "success",
    "skipped_…", or None if never. Messages processed before per-player
    entries existed (one player per message) count via processed_logs.
    """
    async with async_session() as session:
        row = (await session.execute(
            select(LogEntry.status).where(LogEntry.message_id == message_id, LogEntry.player_key == player_key)
        )).scalar()
        if row is not None:
            return row
        legacy = (await session.execute(
            select(ProcessedLog.status).where(ProcessedLog.discord_message_id == message_id)
        )).scalar()
        return legacy


async def message_has_skips(message_id: int) -> bool:
    """Was anyone in this log skipped (rank lock / training ban) rather than credited?"""
    async with async_session() as session:
        row = (await session.execute(
            select(LogEntry.id).where(LogEntry.message_id == message_id, LogEntry.status != "success")
        )).scalar()
        if row is not None:
            return True
        legacy = (await session.execute(
            select(ProcessedLog.id).where(ProcessedLog.discord_message_id == message_id,
                                          ProcessedLog.status != "success")
        )).scalar()
        return legacy is not None


async def record_entry(**fields) -> bool:
    """Save a LogEntry. False if this message+player was already recorded."""
    async with async_session() as session:
        session.add(LogEntry(**fields))
        try:
            await session.commit()
            return True
        except IntegrityError:
            await session.rollback()
            return False


async def delete_entry(message_id: int, player_key: str) -> None:
    async with async_session() as session:
        await session.execute(
            delete(LogEntry).where(LogEntry.message_id == message_id, LogEntry.player_key == player_key)
        )
        await session.execute(delete(ProcessedLog).where(ProcessedLog.discord_message_id == message_id))
        await session.commit()


async def entries_for_scan(scan_id: int) -> list[LogEntry]:
    async with async_session() as session:
        return list((await session.execute(select(LogEntry).where(LogEntry.scan_id == scan_id))).scalars().all())


async def delete_entries_for_scan(scan_id: int) -> None:
    async with async_session() as session:
        await session.execute(delete(LogEntry).where(LogEntry.scan_id == scan_id))
        await session.commit()


async def credits_since(since: datetime, username: str | None = None) -> list[dict]:
    """
    Every credited log since *since* (newest first), optionally for one player:
    [{"username", "when", "ep", "tp", "mp", "dm", "channel_id", "message_id"}].
    """
    out: list[dict] = []
    async with async_session() as session:
        stmt = select(LogEntry).where(LogEntry.created_at >= since, LogEntry.status == "success")
        if username:
            stmt = stmt.where(func.lower(LogEntry.username) == username.lower())
        for e in (await session.execute(stmt)).scalars().all():
            out.append({"username": e.username, "when": e.created_at, "ep": e.ep, "tp": e.tp, "mp": e.mp,
                        "dm": e.dm_name, "channel_id": e.channel_id, "message_id": e.message_id})
        stmt = select(ProcessedLog).where(ProcessedLog.processed_at >= since, ProcessedLog.status == "success")
        if username:
            stmt = stmt.where(func.lower(ProcessedLog.username) == username.lower())
        for p in (await session.execute(stmt)).scalars().all():
            out.append({"username": p.username, "when": p.processed_at, "ep": p.ep_change, "tp": p.tp_change,
                        "mp": p.mp_change, "dm": p.data_manager_name, "channel_id": p.discord_channel_id,
                        "message_id": p.discord_message_id})
    out.sort(key=lambda c: c["when"].replace(tzinfo=None), reverse=True)
    return out


async def last_credit_by_player(since: datetime) -> dict[str, datetime]:
    """{lowercased username: most recent time a log credited them} since *since*."""
    out: dict[str, datetime] = {}
    async with async_session() as session:
        for name, when in (await session.execute(
            select(LogEntry.username, LogEntry.created_at).where(LogEntry.created_at >= since)
        )).all():
            out[name.lower()] = max(out.get(name.lower(), when), when)
        for name, when in (await session.execute(
            select(ProcessedLog.username, ProcessedLog.processed_at).where(ProcessedLog.processed_at >= since)
        )).all():
            out[name.lower()] = max(out.get(name.lower(), when), when)
    return out


# ── Data Manager weekly stats ────────────────────────────────────────

def _is_expired(expires_at: datetime | None) -> bool:
    """True if *expires_at* has passed. SQLite returns naive datetimes; they are stored as UTC."""
    if expires_at is None:
        return False
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) >= expires_at


def _iso_week() -> tuple[int, int]:
    now = datetime.now(timezone.utc)
    iso = now.isocalendar()
    return iso.year, iso.week


async def increment_dm_score(dm_id: int, dm_name: str, logs: int = 1) -> int:
    """Add *logs* to the DM's current-week tally.  Returns new total."""
    year, week = _iso_week()
    async with async_session() as session:
        stmt = select(DataManagerStats).where(
            DataManagerStats.discord_user_id == dm_id,
            DataManagerStats.iso_year == year,
            DataManagerStats.iso_week == week,
        )
        result = await session.execute(stmt)
        row = result.scalar_one_or_none()
        if row is None:
            row = DataManagerStats(
                discord_user_id=dm_id,
                discord_username=dm_name,
                iso_year=year,
                iso_week=week,
                logs_processed=0,
                scans_completed=0,
            )
            session.add(row)
        row.logs_processed += logs
        row.discord_username = dm_name  # keep up to date
        await session.commit()
        return row.logs_processed


async def increment_dm_scans(dm_id: int, dm_name: str) -> None:
    year, week = _iso_week()
    async with async_session() as session:
        stmt = select(DataManagerStats).where(
            DataManagerStats.discord_user_id == dm_id,
            DataManagerStats.iso_year == year,
            DataManagerStats.iso_week == week,
        )
        result = await session.execute(stmt)
        row = result.scalar_one_or_none()
        if row is None:
            row = DataManagerStats(
                discord_user_id=dm_id,
                discord_username=dm_name,
                iso_year=year,
                iso_week=week,
                logs_processed=0,
                scans_completed=0,
            )
            session.add(row)
        row.scans_completed += 1
        row.discord_username = dm_name
        await session.commit()


async def get_dm_stats(dm_id: int) -> list[DataManagerStats]:
    """Return all weekly rows for a DM, most recent first."""
    async with async_session() as session:
        stmt = (
            select(DataManagerStats)
            .where(DataManagerStats.discord_user_id == dm_id)
            .order_by(DataManagerStats.iso_year.desc(), DataManagerStats.iso_week.desc())
        )
        result = await session.execute(stmt)
        return list(result.scalars().all())


async def get_dm_current_week(dm_id: int) -> DataManagerStats | None:
    year, week = _iso_week()
    async with async_session() as session:
        stmt = select(DataManagerStats).where(
            DataManagerStats.discord_user_id == dm_id,
            DataManagerStats.iso_year == year,
            DataManagerStats.iso_week == week,
        )
        result = await session.execute(stmt)
        return result.scalar_one_or_none()


# ── Scan history ─────────────────────────────────────────────────────

async def create_scan_record(
    dm_id: int, dm_name: str, channel_id: int, channel_name: str
) -> int:
    async with async_session() as session:
        rec = ScanHistory(
            data_manager_id=dm_id,
            data_manager_name=dm_name,
            channel_id=channel_id,
            channel_name=channel_name,
            scan_started=datetime.now(timezone.utc),
        )
        session.add(rec)
        await session.commit()
        return rec.id


async def finish_scan_record(scan_id: int, **kwargs) -> None:
    async with async_session() as session:
        stmt = select(ScanHistory).where(ScanHistory.id == scan_id)
        result = await session.execute(stmt)
        rec = result.scalar_one()
        rec.scan_finished = datetime.now(timezone.utc)
        for k, v in kwargs.items():
            if hasattr(rec, k):
                setattr(rec, k, v)
        await session.commit()


# ── Leaderboard queries ──────────────────────────────────────────────

async def get_weekly_leaderboard() -> list[dict]:
    """Top DMs for the current week, sorted by logs processed."""
    year, week = _iso_week()
    async with async_session() as session:
        stmt = (
            select(DataManagerStats)
            .where(
                DataManagerStats.iso_year == year,
                DataManagerStats.iso_week == week,
            )
            .order_by(DataManagerStats.logs_processed.desc())
        )
        result = await session.execute(stmt)
        rows = result.scalars().all()
        return [
            {
                "user_id": r.discord_user_id,
                "username": r.discord_username,
                "logs": r.logs_processed,
                "scans": r.scans_completed,
            }
            for r in rows
        ]


async def get_alltime_leaderboard() -> list[dict]:
    """Top DMs by total logs across all weeks."""
    from sqlalchemy import func
    async with async_session() as session:
        stmt = (
            select(
                DataManagerStats.discord_user_id,
                DataManagerStats.discord_username,
                func.sum(DataManagerStats.logs_processed).label("total_logs"),
                func.sum(DataManagerStats.scans_completed).label("total_scans"),
            )
            .group_by(DataManagerStats.discord_user_id, DataManagerStats.discord_username)
            .order_by(func.sum(DataManagerStats.logs_processed).desc())
        )
        result = await session.execute(stmt)
        rows = result.all()
        return [
            {
                "user_id": r.discord_user_id,
                "username": r.discord_username,
                "logs": r.total_logs or 0,
                "scans": r.total_scans or 0,
            }
            for r in rows
        ]


# ── Edit DM stats ────────────────────────────────────────────────────

async def set_dm_weekly_logs(dm_id: int, dm_name: str, year: int, week: int, logs: int) -> None:
    """Set a DM's log count for a specific week. Creates the row if needed."""
    async with async_session() as session:
        stmt = select(DataManagerStats).where(
            DataManagerStats.discord_user_id == dm_id,
            DataManagerStats.iso_year == year,
            DataManagerStats.iso_week == week,
        )
        result = await session.execute(stmt)
        row = result.scalar_one_or_none()
        if row is None:
            row = DataManagerStats(
                discord_user_id=dm_id,
                discord_username=dm_name,
                iso_year=year,
                iso_week=week,
                logs_processed=logs,
                scans_completed=0,
            )
            session.add(row)
        else:
            row.logs_processed = logs
            row.discord_username = dm_name
        await session.commit()


async def add_dm_logs(dm_id: int, dm_name: str, logs: int) -> int:
    """Add (or subtract) logs from a DM's current week. Returns new total."""
    year, week = _iso_week()
    async with async_session() as session:
        stmt = select(DataManagerStats).where(
            DataManagerStats.discord_user_id == dm_id,
            DataManagerStats.iso_year == year,
            DataManagerStats.iso_week == week,
        )
        result = await session.execute(stmt)
        row = result.scalar_one_or_none()
        if row is None:
            row = DataManagerStats(
                discord_user_id=dm_id,
                discord_username=dm_name,
                iso_year=year,
                iso_week=week,
                logs_processed=max(0, logs),
                scans_completed=0,
            )
            session.add(row)
        else:
            row.logs_processed = max(0, row.logs_processed + logs)
            row.discord_username = dm_name
        await session.commit()
        return row.logs_processed

# ── Command logging ──────────────────────────────────────────────────

# Set by the bot at start-up: posts each logged command to the audit channel.
audit_hook = None


async def log_command(
    user_id: int, username: str, command: str,
    details: str | None = None, channel_name: str = "",
) -> None:
    async with async_session() as session:
        entry = CommandLog(
            discord_user_id=user_id,
            discord_username=username,
            command=command,
            details=details,
            channel_name=channel_name,
        )
        session.add(entry)
        await session.commit()
    await audit(f"`/{command}` by **{username}**" + (f" — {details}" if details else ""))


async def audit(text: str) -> None:
    """Post a line to the audit channel, if one is set. Never raises."""
    if audit_hook is None:
        return
    try:
        await audit_hook(text)
    except Exception:
        logger.exception("Audit post failed.")


# ── Settings ─────────────────────────────────────────────────────────

async def get_setting(key: str, default: str = "") -> str:
    async with async_session() as session:
        row = await session.get(Setting, key)
        return row.value if row else default


async def set_setting(key: str, value: str | None) -> None:
    """Save a setting; None deletes it."""
    async with async_session() as session:
        row = await session.get(Setting, key)
        if value is None:
            if row:
                await session.delete(row)
        elif row:
            row.value = value
        else:
            session.add(Setting(key=key, value=value))
        await session.commit()


async def recent_scans(channel_id: int, limit: int = 10) -> list[ScanHistory]:
    async with async_session() as session:
        stmt = (select(ScanHistory).where(ScanHistory.channel_id == channel_id)
                .order_by(ScanHistory.id.desc()).limit(limit))
        return list((await session.execute(stmt)).scalars().all())


async def get_recent_commands(hours: int = 24) -> list[CommandLog]:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    async with async_session() as session:
        stmt = (
            select(CommandLog)
            .where(CommandLog.executed_at >= cutoff)
            .order_by(CommandLog.executed_at.desc())
        )
        result = await session.execute(stmt)
        return list(result.scalars().all())

# ── Rank lock ────────────────────────────────────────────────────────

async def ranklock_player(username: str, locked_by_id: int, locked_by_name: str, reason: str | None = None, hours: int | None = None) -> bool:
    """Lock a player. Returns True if newly locked, False if already locked."""
    async with async_session() as session:
        stmt = select(RankLock).where(RankLock.username == username.lower())
        result = await session.execute(stmt)
        existing = result.scalar_one_or_none()
        if existing:
            if not _is_expired(existing.expires_at):
                return False
            await session.delete(existing)
            await session.flush()
        expires = datetime.now(timezone.utc) + timedelta(hours=hours) if hours else None
        lock = RankLock(
            username=username.lower(),
            locked_by_id=locked_by_id,
            locked_by_name=locked_by_name,
            reason=reason,
            expires_at=expires,
        )
        session.add(lock)
        await session.commit()
        return True


async def unranklock_player(username: str) -> bool:
    """Unlock a player. Returns True if unlocked, False if wasn't locked."""
    async with async_session() as session:
        stmt = select(RankLock).where(RankLock.username == username.lower())
        result = await session.execute(stmt)
        existing = result.scalar_one_or_none()
        if not existing:
            return False
        await session.delete(existing)
        await session.commit()
        return True


async def is_ranklocked(username: str) -> RankLock | None:
    """Check if a player is rank-locked. Auto-removes expired locks."""
    async with async_session() as session:
        stmt = select(RankLock).where(RankLock.username == username.lower())
        result = await session.execute(stmt)
        lock = result.scalar_one_or_none()
        if lock is None:
            return None
        # Check if expired
        if _is_expired(lock.expires_at):
            await session.delete(lock)
            await session.commit()
            return None
        return lock


async def get_all_ranklocks() -> list[RankLock]:
    async with async_session() as session:
        stmt = select(RankLock).order_by(RankLock.locked_at.desc())
        result = await session.execute(stmt)
        return [lock for lock in result.scalars().all() if not _is_expired(lock.expires_at)]


# ── Training ban functions ──────────────────────────────────────────

def _ban_keys(stored: str) -> set[str]:
    """A ban saved as "jessica cruz | smaxhy" (older bans used the nickname) matches "smaxhy" too."""
    from parser.names import name_key
    keys = {name_key(stored)}
    if "|" in stored:
        keys.add(name_key(stored.rsplit("|", 1)[1]))
    return keys


# When the next training ban runs out, so the 5-minute check only queries the
# database when one actually expires. "unknown" = read it from the database once.
_next_ban_expiry: object = "unknown"


def forget_ban_expiry() -> None:
    global _next_ban_expiry
    _next_ban_expiry = "unknown"


async def trainingban_player(
    username: str,
    banned_by_id: int,
    banned_by_name: str,
    discord_id: int | None = None,
    reason: str | None = None,
    hours: int | None = None,
) -> bool:
    """Ban a player from training. Returns True if newly banned, False if already banned."""
    async with async_session() as session:
        bans = list((await session.execute(select(TrainingBan))).scalars().all())
        for ban in bans:
            same = (discord_id is not None and ban.discord_id == discord_id) or (
                _ban_keys(username) & _ban_keys(ban.username))
            if same and not _is_expired(ban.expires_at):
                return False
            if same:  # an expired one still waiting for clean-up — replace it
                await session.delete(ban)
        await session.flush()
        expires = datetime.now(timezone.utc) + timedelta(hours=hours) if hours else None
        forget_ban_expiry()
        session.add(TrainingBan(
            username=username.strip().lower(),
            discord_id=discord_id,
            banned_by_id=banned_by_id,
            banned_by_name=banned_by_name,
            reason=reason,
            expires_at=expires,
        ))
        await session.commit()
        return True


async def trainingunban_player(username: str, discord_id: int | None = None) -> bool:
    """Lift a ban, found by Discord account first, then username. True if one was removed."""
    async with async_session() as session:
        bans = list((await session.execute(select(TrainingBan))).scalars().all())
        hits = [b for b in bans if discord_id is not None and b.discord_id == discord_id]
        if not hits:
            hits = [b for b in bans if _ban_keys(username) & _ban_keys(b.username)]
        for ban in hits:
            await session.delete(ban)
        await session.commit()
        forget_ban_expiry()
        return bool(hits)


async def is_trainingbanned(username: str) -> TrainingBan | None:
    """The active ban for this (sheet) username, if any. Expired bans don't count."""
    from parser.names import name_key
    key = name_key(username)
    async with async_session() as session:
        for ban in (await session.execute(select(TrainingBan))).scalars().all():
            if key in _ban_keys(ban.username) and not _is_expired(ban.expires_at):
                return ban
    return None


async def get_all_trainingbans() -> list[TrainingBan]:
    """All active (not expired) training bans, newest first."""
    async with async_session() as session:
        stmt = select(TrainingBan).order_by(TrainingBan.banned_at.desc())
        return [b for b in (await session.execute(stmt)).scalars().all() if not _is_expired(b.expires_at)]


async def pop_expired_trainingbans() -> list[TrainingBan]:
    """Delete and return bans whose time is up (the caller restores channel access)."""
    global _next_ban_expiry
    if _next_ban_expiry is None:
        return []                                    # no timed bans at all
    if _next_ban_expiry != "unknown" and not _is_expired(_next_ban_expiry):
        return []                                    # nothing due yet — leave the database asleep
    async with async_session() as session:
        bans = list((await session.execute(select(TrainingBan))).scalars().all())
        expired = [b for b in bans if _is_expired(b.expires_at)]
        for ban in expired:
            await session.delete(ban)
        await session.commit()
        upcoming = [b.expires_at for b in bans if b.expires_at and b not in expired]
        _next_ban_expiry = min(upcoming, key=lambda t: t.replace(tzinfo=None)) if upcoming else None
        return expired
