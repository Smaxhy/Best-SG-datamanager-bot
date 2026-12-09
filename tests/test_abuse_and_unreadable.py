"""Unreadable logs are flagged (never silently skipped); /logcount and 🚨 log alerts."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from discord import app_commands

from commands import admin, insights
from commands import scan as scan_cmd
from services import database_service as db
from services import discord_service as scan
from tests.fakes import install_sheets, rook_sheet
from tests.test_features_batch2 import DeletingChannel, _autoscan_once, _cb, _inter
from tests.test_fixes_batch1 import Msg


@pytest.fixture(autouse=True)
def _setup(fresh_db, monkeypatch):
    monkeypatch.setattr(scan_cmd.config, "DATA_MANAGER_ROLE_ID", 7)
    monkeypatch.setattr(scan_cmd.config, "STAFF_ROLE_ID", 11)
    monkeypatch.setattr(db, "audit_hook", None)
    scan._alerted.clear()
    yield


async def _credit(name, n, hours_ago=1, ep=1):
    for i in range(n):
        await db.record_entry(message_id=1000 + i + hash(name) % 1000 * 100, channel_id=5, scan_id=1,
                              player_key=name.lower(), username=name, lore_name=None, sheet_name="[D] ROOK",
                              ep=ep, tp=0, mp=0, status="success", dm_id=9, dm_name="Max")


# ── unreadable logs ──────────────────────────────────────────────────

@pytest.mark.parametrize("text,looks", [
    ("Smaxhy got 2 ep for the raid", True), ("ep 2 tp 1", True), ("Username Smaxhy", True),
    ("thanks for hosting!", False), ("good game everyone", False),
])
def test_what_counts_as_meant_to_be_a_log(text, looks):
    assert scan._looks_like_log(text) is looks


async def test_unreadable_logs_are_flagged_kept_and_reported(monkeypatch):
    install_sheets(monkeypatch, rook_sheet(charlie=[["PVT", "Bob", "Bob Jones", "1", "0", "0"]]))
    good = Msg(1, "Username: Bob\nEP: 2")
    garbled = Msg(2, "bob did great 2ep maybe")           # mentions EP but no player can be read
    chat = Msg(3, "thanks for hosting!")
    channel = DeletingChannel([good, garbled, chat])
    audit, _ = await _autoscan_once(monkeypatch, channel)

    assert garbled.mine() == ["⚠️"] and chat.mine() == []
    assert channel.deleted == [1]                         # garbled log kept for a human
    assert "**❓ Couldn't read the log (1)**\n• “bob did great 2ep maybe”" in audit[0]


async def test_scan_summary_counts_unreadable(monkeypatch):
    install_sheets(monkeypatch, rook_sheet())
    channel = DeletingChannel([Msg(1, "ep 2 for everyone lol")])
    result = await scan.run_scan(channel, SimpleNamespace(id=42, bot=False, __str__=lambda s: "Max"))
    assert result.unreadable == 1 and result.new_flags == 1


# ── /logcount ────────────────────────────────────────────────────────

async def test_logcount_ranks_players_and_flags_heavy_loggers(monkeypatch):
    await _credit("Spammer", 25)
    await _credit("Normal", 2)
    inter = _inter()
    await _cb(insights, "logcount")(inter, 1, None)
    out = "\n".join(inter.sent)
    assert "1. **Spammer** — 25 log(s)" in out and "🚨" in out.split("\n")[1]
    assert "2. **Normal** — 2 log(s)" in out and "🚨" not in [l for l in out.split("\n") if "Normal" in l][0]


async def test_logcount_for_one_player_lists_each_log():
    await _credit("Bob", 3, ep=2)
    inter = _inter()
    inter.guild = SimpleNamespace(id=777, members=[])
    await _cb(insights, "logcount")(inter, 7, "bob")
    out = "\n".join(inter.sent)
    assert "**3 log(s)** · EP +6" in out and out.count("· by Max") == 3
    assert "https://discord.com/channels/777/5/" in out


async def test_logcount_nothing():
    inter = _inter()
    await _cb(insights, "logcount")(inter, 7, None)
    assert "No counted logs" in inter.sent[0]


# ── 🚨 alerts ────────────────────────────────────────────────────────

async def test_alert_fires_once_and_again_only_if_it_keeps_going(monkeypatch):
    posted = []

    async def hook(text):
        posted.append(text)

    monkeypatch.setattr(db, "audit_hook", hook)
    await _credit("Spammer", 11)
    await scan.check_log_alerts(["Spammer"])
    assert len(posted) == 1 and posted[0].startswith("# 🚨 High log activity\n")
    assert "**Spammer** has had **11 logs** counted in the last **24h** (alert level: 10)" in posted[0]
    assert "nothing was blocked" in posted[0]
    await scan.check_log_alerts(["Spammer"])
    assert len(posted) == 1                                  # no repeat for the same count
    await db.record_entry(message_id=99999, channel_id=5, scan_id=2, player_key="spammer", username="Spammer",
                          lore_name=None, sheet_name="[D] ROOK", ep=1, tp=0, mp=0, status="success",
                          dm_id=9, dm_name="Max")
    await scan.check_log_alerts(["Spammer"])
    assert len(posted) == 2 and "**12 logs**" in posted[1]


async def test_alert_respects_the_limit_and_can_be_turned_off(monkeypatch):
    posted = []

    async def hook(text):
        posted.append(text)

    monkeypatch.setattr(db, "audit_hook", hook)
    await _credit("Busy", 4)
    assert await scan.check_log_alerts(["Busy"]) == []        # 4 ≤ 10 (default)

    inter = _inter(role=11)
    await _cb(admin, "logalert")(inter, 3, 24)
    assert "more than **3** logs" in inter.sent[0] and "Nothing is blocked" in inter.sent[0]
    assert len(await scan.check_log_alerts(["Busy"])) == 1

    scan._alerted.clear()
    inter = _inter(role=11)
    await _cb(admin, "logalert")(inter, 0, 24)
    assert "Alerts off" in inter.sent[0]
    assert await scan.check_log_alerts(["Busy"]) == []


async def test_logalert_is_staff_only():
    inter = _inter(role=7)
    await _cb(admin, "logalert")(inter, 3, 24)
    assert "Only Staff or NCOs" in inter.sent[0]


async def test_a_scan_triggers_the_alert(monkeypatch):
    install_sheets(monkeypatch, rook_sheet(charlie=[["PVT", "Bob", "Bob Jones", "1", "0", "0"]]))
    await _credit("Bob", 10)
    posted = []

    async def hook(text):
        posted.append(text)

    monkeypatch.setattr(db, "audit_hook", hook)
    await scan.run_scan(DeletingChannel([Msg(1, "Username: Bob\nEP: 1")]),
                        SimpleNamespace(id=42, bot=False, __str__=lambda s: "Max"))
    assert any("**Bob** has had **11 logs**" in p for p in posted)
