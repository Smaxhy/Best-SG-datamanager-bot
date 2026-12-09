"""
The six fixes: no double counting (✅ reactions, safe force), exact /deathlog
with confirmation, one-rank-up /promote, working training bans, several
players per log, and one-line stats read correctly.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import discord
import pytest
from discord import app_commands
from sqlalchemy import update

import config
from commands import deathlog, trainingban
from models import TrainingBan
from parser.log_parser import parse_log, parse_logs
from services import database_service as db
from services import discord_service as scan
from services import sheets_service as sheets
from tests.fakes import FakeChannel, FakeMember, ancillary_sheet, bastion_sheet, install_sheets, rook_sheet
from tests.test_scan import FakeSheets, _processed_rows, _row


@pytest.fixture(autouse=True)
def _db(fresh_db):
    yield


class Msg:
    """A Discord message that can carry the bot's reactions."""

    def __init__(self, mid, content):
        self.id, self.content, self.embeds, self.mentions = mid, content, [], []
        self.author = SimpleNamespace(bot=False)
        self.reactions = []

    async def add_reaction(self, emoji):
        self.reactions.append(SimpleNamespace(emoji=emoji, me=True))

    async def remove_reaction(self, emoji, member):
        self.reactions = [r for r in self.reactions if r.emoji != emoji]

    def mine(self):
        return [r.emoji for r in self.reactions if r.me]


async def _scan(messages, **kw):
    channel = FakeChannel(messages)
    channel.guild = SimpleNamespace(me=SimpleNamespace(id=1, bot=True))   # the bot itself
    return await scan.run_scan(channel, FakeMember(42, "Max"), **kw)


# ── one-line stats ───────────────────────────────────────────────────

@pytest.mark.parametrize("line,expected", [
    ("EP: 2 TP: 1", (2, 1, 0)),
    ("EP 3 TP 1 MP 2", (3, 1, 2)),
    ("EP: 1, TP: 4, MP: 2", (1, 4, 2)),
    ("2 EP 1 TP", (2, 1, 0)),
    ("1 ep 2 tp 3 mp", (1, 2, 3)),
    ("**EP:** 2 **TP:** 1", (2, 1, 0)),
])
def test_one_line_stats_are_read_correctly(line, expected):
    p = parse_log(f"Username: Smaxhy\n{line}")
    assert (p.ep, p.tp, p.mp) == expected


# ── several players in one log ───────────────────────────────────────

def test_parse_several_players():
    logs = parse_logs("Username: A\nLore name: Al A\nEP: 2\n\nUsername: B\nEP: 1 TP: 1")
    assert [(l.username, l.lore_name, l.ep, l.tp) for l in logs] == [("A", "Al A", 2, 0), ("B", None, 1, 1)]


def test_shared_stats_header_applies_to_everyone_without_their_own():
    logs = parse_logs("Raid attendance — EP: 2 TP: 1\nUsername: A\nUsername: B\nEP: 4")
    assert [(l.username, l.ep, l.tp) for l in logs] == [("A", 2, 1), ("B", 4, 0)]


async def test_scan_credits_every_player_in_a_log_once(monkeypatch):
    fake = FakeSheets(monkeypatch, [_row("Bob", "Bob Jones"), _row("Al", "Al Smith")])
    msg = Msg(1, "Username: Bob\nEP: 2\nUsername: Al\nEP: 1 TP: 1")
    result = await _scan([msg])
    assert sorted(fake.updates) == [("Al", 1, 1, 0), ("Bob", 2, 0, 0)]
    assert result.new_processed == 2
    assert len(await _processed_rows()) == 2
    # DM credit is one per log message, not per player
    assert (await db.get_dm_current_week(42)).logs_processed == 1
    # second scan: nothing more
    again = await _scan([Msg(1, msg.content)])
    assert again.new_processed == 0 and len(fake.updates) == 2


async def test_one_unknown_player_doesnt_block_the_rest(monkeypatch):
    fake = FakeSheets(monkeypatch, [_row("Bob", "Bob Jones")])
    msg = Msg(1, "Username: Bob\nEP: 2\nUsername: Ghost\nEP: 1")
    result = await _scan([msg])
    assert fake.updates == [("Bob", 2, 0, 0)] and result.players_not_found == 1
    assert msg.mine() == ["⚠️"]


# ── no double counting ───────────────────────────────────────────────

async def test_counted_logs_get_a_tick_and_are_never_recounted_even_after_a_db_wipe(monkeypatch):
    fake = FakeSheets(monkeypatch, [_row("Bob", "Bob Jones")])
    msg = Msg(1, "Username: Bob\nEP: 2")
    await _scan([msg])
    assert msg.mine() == ["✅"]

    # Redeploy without a volume: the bot forgets everything…
    from models.base import Base
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)

    result = await _scan([msg])
    assert fake.updates == [("Bob", 2, 0, 0)]          # …but the ✅ stops a second credit
    assert result.already_processed == 1 and result.new_processed == 0


async def test_flagged_log_gets_a_warning_then_a_tick_once_fixed(monkeypatch):
    fake = FakeSheets(monkeypatch, [])
    msg = Msg(1, "Username: Bob\nEP: 2")
    await _scan([msg])
    assert msg.mine() == ["⚠️"]
    fake.players["bob"] = _row("Bob", "Bob Jones")
    await _scan([msg])
    assert msg.mine() == ["✅"] and fake.updates == [("Bob", 2, 0, 0)]


# ── /promote rank steps ──────────────────────────────────────────────

@pytest.mark.parametrize("cur,new,ok", [
    ("RCT", "PVT", True), ("PVT", "PFC", True), ("PFC", "LCPL", True), ("", "PVT", True),
    ("PVT", "PVT", False), ("PVT", "LCPL", False), ("PFC", "PVT", False), ("SGT", "LCPL", False),
])
def test_rank_steps(cur, new, ok):
    assert (sheets.rank_step_problem(cur, new, "X") is None) is ok


async def test_promote_to_same_rank_takes_no_points(monkeypatch):
    ws = rook_sheet(charlie=[["PFC", "Smaxhy", "J C", "20", "20", "5"]])
    install_sheets(monkeypatch, ws)
    with pytest.raises(ValueError, match="already"):
        await sheets.promote_rank(await sheets.find_player("Smaxhy"), "PFC")
    assert ws.update_calls == []


async def test_promote_cannot_skip_ranks_but_fieldpromo_can(monkeypatch):
    ws = rook_sheet(charlie=[["RCT", "Smaxhy", "J C", "30", "30", "5"]])
    install_sheets(monkeypatch, ws)
    with pytest.raises(ValueError, match="one rank at a time"):
        await sheets.promote_rank(await sheets.find_player("Smaxhy"), "PFC")
    await sheets.promote_rank(await sheets.find_player("Smaxhy"), "PFC", force=True)
    assert ws.cell(2, 5) == "PFC"


async def test_transfer_rank_rules(monkeypatch):
    rook = rook_sheet(delta=[["PVT", "Mover", "M M", "0", "0", "0"]])
    anc = ancillary_sheet(players=[["", "Rec", "R R", "30", "30", "5", "", ""]])
    install_sheets(monkeypatch, rook, bastion_sheet(), anc)
    with pytest.raises(ValueError, match="keeps"):
        await sheets.transfer_player(await sheets.find_player("Mover"), "[D] BASTION", "Alpha", "PFC")
    with pytest.raises(ValueError, match="one rank at a time"):
        await sheets.transfer_player(await sheets.find_player("Rec"), "[D] ROOK", "Charlie", "PFC")
    await sheets.transfer_player(await sheets.find_player("Rec"), "[D] ROOK", "Charlie", "PVT")


# ── training bans ────────────────────────────────────────────────────

def test_roblox_name_from_nickname():
    assert trainingban.roblox_name(SimpleNamespace(display_name="Jessica Cruz | Smaxhy")) == "Smaxhy"
    assert trainingban.roblox_name(SimpleNamespace(display_name="Smaxhy")) == "Smaxhy"


async def test_ban_blocks_scan_points_by_sheet_username(monkeypatch):
    fake = FakeSheets(monkeypatch, [_row("Bob", "Bob Jones")])
    await db.trainingban_player("Bob", 1, "NCO", discord_id=55, reason="late")
    result = await _scan([Msg(1, "Username: Bob\nEP: 2")])
    assert fake.updates == [] and "training banned" in result.flagged_messages[0]


async def test_old_bans_saved_under_the_nickname_still_match():
    await db.trainingban_player("Bob Jones | Bob", 1, "NCO")
    assert await db.is_trainingbanned("bob") is not None


async def test_unban_by_discord_account_after_a_nickname_change():
    await db.trainingban_player("Bob", 1, "NCO", discord_id=55)
    assert await db.trainingunban_player("Totally Renamed", discord_id=55) is True
    assert await db.is_trainingbanned("Bob") is None


async def test_expired_ban_gives_the_channel_back():
    await db.trainingban_player("Bob", 1, "NCO", discord_id=55, hours=1)
    async with db.async_session() as s:
        await s.execute(update(TrainingBan).values(expires_at=datetime.now(timezone.utc) - timedelta(minutes=1)))
        await s.commit()
    assert await db.is_trainingbanned("Bob") is None          # no longer active…
    assert len(await db.get_all_trainingbans()) == 0

    restored, posted = [], []

    class Chan:
        guild = SimpleNamespace(get_member=lambda i: SimpleNamespace(id=i))

        async def set_permissions(self, target, overwrite=None, reason=None):
            restored.append((target.id, overwrite))

        async def send(self, text, **kw):
            posted.append(text)

    chans = {trainingban.TRAINING_CHANNEL_ID: Chan(), trainingban.TRAINING_BAN_LOG_CHANNEL_ID: Chan()}
    bot = SimpleNamespace(get_channel=lambda i: chans.get(i))
    assert await trainingban.expire_training_bans(bot) == 1   # …and access is restored
    assert restored == [(55, None)] and "expired" in posted[0]
    assert await trainingban.expire_training_bans(bot) == 0


async def test_rebanning_after_expiry_works():
    await db.trainingban_player("Bob", 1, "NCO", discord_id=55, hours=1)
    async with db.async_session() as s:
        await s.execute(update(TrainingBan).values(expires_at=datetime.now(timezone.utc) - timedelta(minutes=1)))
        await s.commit()
    assert await db.trainingban_player("Bob", 1, "NCO", discord_id=55) is True


# ── /deathlog confirmation ───────────────────────────────────────────

def _inter(uid=42):
    sent, views, edits = [], [], []

    async def send(content=None, view=None, **kw):
        sent.append(content if content is not None else kw.get("embed"))
        views.append(view)

    async def noop(**kw):
        pass

    async def edit(**kw):
        edits.append(kw)

    return SimpleNamespace(
        guild=object(), user=SimpleNamespace(id=uid, roles=[SimpleNamespace(id=7)], mention="<@x>"),
        response=SimpleNamespace(defer=noop, send_message=send, edit_message=edit),
        followup=SimpleNamespace(send=send), channel=SimpleNamespace(name="c"),
        message=SimpleNamespace(content="preview"), sent=sent, views=views, edits=edits,
    )


@pytest.fixture
def deathlog_cb(monkeypatch):
    monkeypatch.setattr(deathlog.config, "DATA_MANAGER_ROLE_ID", 7)
    client = discord.Client(intents=discord.Intents.none())
    tree = app_commands.CommandTree(client)
    deathlog.register(tree, client)
    return tree.get_command("deathlog").callback


async def test_deathlog_asks_first_then_removes(deathlog_cb, monkeypatch):
    rook = rook_sheet(charlie=[["PVT", "Ghost", "Gus Host", "1", "1", "1"], ["PVT", "Keep", "K K", "0", "0", "0"]])
    install_sheets(monkeypatch, rook)
    inter = _inter()
    await deathlog_cb(inter, "ghost")
    assert "About to remove **Ghost**" in inter.sent[0] and rook.cell(2, 6) == "Ghost"   # nothing yet

    intruder = _inter(99)
    assert await inter.views[0].interaction_check(intruder) is False

    press = _inter()
    await inter.views[0].remove_button.callback(press)
    assert rook.cell(2, 6) == "Keep"
    assert any(isinstance(x, discord.Embed) and "wiped" in x.description for x in press.sent)


async def test_deathlog_cancel_and_ambiguous(deathlog_cb, monkeypatch):
    rook = rook_sheet(charlie=[["PVT", "A", "Sam Cole", "0", "0", "0"], ["PVT", "B", "Sam Cole", "0", "0", "0"]])
    install_sheets(monkeypatch, rook)
    inter = _inter()
    await deathlog_cb(inter, "Sam Cole")
    assert "several players (A, B)" in inter.sent[0]

    inter = _inter()
    await deathlog_cb(inter, "A")
    press = _inter()
    await inter.views[0].cancel_button.callback(press)
    assert rook.cell(2, 6) == "A" and "Cancelled" in press.edits[0]["content"]


# ── storage check ────────────────────────────────────────────────────

def test_storage_status(monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", "postgresql+asyncpg://u@h/db")
    assert config.storage_status()[0] is True
    monkeypatch.setattr(config, "DATABASE_URL", "sqlite+aiosqlite:///./data/bot.db")
    monkeypatch.setattr(config, "_VOLUME", "")
    monkeypatch.setenv("RAILWAY_ENVIRONMENT", "production")
    ok, text = config.storage_status()
    assert ok is False and "wiped on every redeploy" in text
    monkeypatch.setattr(config, "_VOLUME", "/data")
    monkeypatch.setattr(config, "DATABASE_URL", "sqlite+aiosqlite:////data/bot.db")
    assert config.storage_status()[0] is True
