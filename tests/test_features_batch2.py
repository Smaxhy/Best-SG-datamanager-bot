"""/eligible, /whois, /inactive, /undoscan, audit channel, automatic scans."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import discord
import pytest
from discord import app_commands

from commands import admin, insights, undoscan
from commands import scan as scan_cmd
from services import database_service as db
from services import discord_service as scan
from services import sheets_service as sheets
from tests.fakes import FakeChannel, FakeMember, ancillary_sheet, install_sheets, rook_sheet
from tests.test_fixes_batch1 import Msg


@pytest.fixture(autouse=True)
def _db(fresh_db, monkeypatch):
    monkeypatch.setattr(scan_cmd.config, "DATA_MANAGER_ROLE_ID", 7)
    monkeypatch.setattr(scan_cmd.config, "STAFF_ROLE_ID", 11)
    monkeypatch.setattr(db, "audit_hook", None)
    scan_cmd._scans_running.clear()
    yield


def _inter(role=7, uid=42, guild=None):
    sent, views, edits = [], [], []

    async def send(content=None, view=None, **kw):
        sent.append(content if content is not None else kw.get("embed"))
        views.append(view)

    async def noop(**kw):
        pass

    async def edit(**kw):
        edits.append(kw)

    return SimpleNamespace(
        guild=guild or SimpleNamespace(members=[]),
        user=SimpleNamespace(id=uid, roles=[SimpleNamespace(id=role)], mention="<@x>", __str__=lambda s: "Max"),
        response=SimpleNamespace(defer=noop, send_message=send, edit_message=edit),
        followup=SimpleNamespace(send=send), channel=SimpleNamespace(name="cmds"),
        message=SimpleNamespace(content="preview"), sent=sent, views=views, edits=edits,
    )


def _cb(module, name):
    client = discord.Client(intents=discord.Intents.none())
    tree = app_commands.CommandTree(client)
    module.register(tree, client)
    cmd = tree.get_command(name)
    return cmd.callback if not isinstance(cmd, app_commands.Group) else cmd


def _anc(*players):
    """Ancillary with EXAM ticks and a SCOUTED column."""
    return ancillary_sheet(players=[list(p) for p in players])


# ── eligibility ──────────────────────────────────────────────────────

def test_eligibility_rules():
    base = {"unit": "ANCILLARY", "rank": "RCT", "mp": 0, "exam": True, "scouted": True}
    assert insights.eligibility({**base, "ep": 4, "tp": 1})[:2] == ("PVT", "ready")
    assert insights.eligibility({**base, "ep": 4, "tp": 1, "scouted": False}) == ("PVT", "points", ["scouted"])
    assert insights.eligibility({**base, "ep": 3, "tp": 1})[1] == "short"
    assert insights.eligibility({**base, "rank": "PVT", "ep": 9, "tp": 4})[:2] == ("PFC", "ready")
    assert insights.eligibility({**base, "rank": "LCPL", "ep": 99, "tp": 99}) is None


async def test_eligible_command(monkeypatch):
    install_sheets(monkeypatch,
                   rook_sheet(charlie=[["PVT", "vet", "V V", "9", "4", "0"], ["PVT", "locked", "L L", "9", "4", "0"],
                                       ["PVT", "short", "S S", "2", "0", "0"]]),
                   _anc(["RCT", "rec", "R R", "4", "1", "0", "TRUE", "TRUE"],
                        ["RCT", "noscout", "N N", "4", "1", "0", "TRUE", "FALSE"]))
    await db.ranklock_player("locked", 1, "NCO")
    inter = _inter()
    await _cb(insights, "eligible")(inter)
    out = "\n".join(inter.sent)
    assert "**vet** (Rook Charlie) PVT → **PFC**" in out and "**rec** (Ancillary) RCT → **PVT**" in out
    assert "**noscout**" in out and "needs scouted" in out
    assert "locked**" not in out and "short" not in out.split("Ready")[1]
    assert "1 rank-locked" in out


# ── /whois ───────────────────────────────────────────────────────────

async def test_whois(monkeypatch):
    install_sheets(monkeypatch, rook_sheet(charlie=[["PVT", "Smaxhy", "Jessica Cruz", "9", "4", "0"]]))
    await db.trainingban_player("Smaxhy", 1, "NCO", reason="late")
    member = SimpleNamespace(display_name="Jessica Cruz | Smaxhy", name="smax", global_name=None, bot=False)
    inter = _inter(guild=SimpleNamespace(members=[member]))
    await _cb(insights, "whois")(inter, "smaxhy")
    embed = inter.sent[0]
    fields = {f.name: f.value for f in embed.fields}
    assert embed.title == "👤 Smaxhy" and "Jessica Cruz" in embed.description
    assert "**PVT** · EP 9 · TP 4 · MP 0" in fields["Rook Charlie — row 3"]
    assert "Ready for **PFC**" in fields["Next rank"]
    assert "Training banned — late" in fields["Status"]
    assert fields["Discord"] == "Jessica Cruz | Smaxhy"


# ── /inactive ────────────────────────────────────────────────────────

async def test_inactive(monkeypatch):
    install_sheets(monkeypatch, rook_sheet(charlie=[["PVT", "busy", "B B", "0", "0", "0"], ["PVT", "lazy", "L L", "0", "0", "0"]]))
    await db.record_entry(message_id=1, channel_id=1, scan_id=1, player_key="busy", username="busy", lore_name=None,
                          sheet_name="[D] ROOK", ep=1, tp=0, mp=0, status="success", dm_id=1, dm_name="x")
    inter = _inter()
    await _cb(insights, "inactive")(inter, 14)
    out = "\n".join(inter.sent)
    assert "1 player(s)" in out and "lazy" in out and "busy" not in out


# ── /undoscan ────────────────────────────────────────────────────────

class LogChannel(FakeChannel):
    def __init__(self, messages):
        super().__init__(messages)
        self.mention = "<#500>"
        self.guild = SimpleNamespace(me=SimpleNamespace(id=1, bot=True))

    async def fetch_message(self, mid):
        return next(m for m in self._messages if m.id == mid)


async def test_undoscan_takes_points_back_and_allows_a_rescan(monkeypatch):
    rook = rook_sheet(charlie=[["PVT", "Bob", "Bob Jones", "1", "0", "0"]])
    install_sheets(monkeypatch, rook)
    msg = Msg(1, "Username: Bob\nEP: 2\nTP: 1")
    channel = LogChannel([msg])
    await scan.run_scan(channel, FakeMember(42, "Max"))
    assert (rook.cell(2, 8), rook.cell(2, 9)) == ("3", "1") and msg.mine() == ["✅"]

    inter = _inter()
    await _cb(undoscan, "undoscan")(inter, channel)
    assert "1 credit(s) will be taken back" in inter.sent[0] and "**Bob** EP 2 TP 1" in inter.sent[0]
    assert rook.cell(2, 8) == "3"                                   # nothing yet

    press = _inter()
    await inter.views[0].confirm_button.callback(press)
    assert (rook.cell(2, 8), rook.cell(2, 9)) == ("1", "0")        # back to before
    assert msg.mine() == [] and "Scan undone" in press.sent[0]
    assert (await db.get_dm_current_week(42)).logs_processed == 0

    await scan.run_scan(channel, FakeMember(42, "Max"))             # can be counted again
    assert rook.cell(2, 8) == "3"


async def test_undoscan_nothing_to_undo(monkeypatch):
    install_sheets(monkeypatch, rook_sheet())
    inter = _inter()
    await _cb(undoscan, "undoscan")(inter, LogChannel([]))
    assert "No recent scan" in inter.sent[0]


# ── audit channel ────────────────────────────────────────────────────

async def test_audit_hook_posts_every_logged_command():
    posted = []

    class Chan:
        async def send(self, text, **kw):
            posted.append(text)

    bot = SimpleNamespace(get_channel=lambda cid: Chan() if cid == 900 else None)
    admin.install_audit_hook(bot)
    await db.log_command(1, "Max", "promote", details="Bob → PFC")
    assert posted == []                                             # no audit channel yet
    await db.set_setting(admin.AUDIT_KEY, "900")
    await db.log_command(1, "Max", "promote", details="Bob → PFC")
    assert posted == ["`/promote` by **Max** — Bob → PFC"]


async def test_setaudit_is_staff_only():
    inter = _inter(role=7)
    await _cb(admin, "setaudit")(inter, None)
    assert "Only Staff or NCOs" in inter.sent[0]


# ── automatic scans ──────────────────────────────────────────────────

async def test_autoscan_runs_when_due_and_reports_to_audit(monkeypatch):
    rook = rook_sheet(charlie=[["PVT", "Bob", "Bob Jones", "1", "0", "0"]])
    install_sheets(monkeypatch, rook)
    channel = LogChannel([Msg(1, "Username: Bob\nEP: 2")])
    channel.name = "rook-logs"
    posted = []

    async def hook(text):
        posted.append(text)

    monkeypatch.setattr(db, "audit_hook", hook)
    bot = SimpleNamespace(get_channel=lambda cid: channel if cid == channel.id else None,
                          user=SimpleNamespace(id=1, bot=True, __str__=lambda s: "Bot"))
    await admin.save_autoscans({str(channel.id): {"hours": 6, "last": None}})

    now = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
    assert await admin.run_due_autoscans(bot, now) == 1
    assert rook.cell(2, 8) == "3"
    assert posted == ["🤖 Auto-scan **#rook-logs**\n✅ **1 log(s) credited** to **1 player(s)** · EP +2 · TP +0 · MP +0"
                      "\n\n**✅ Credited**\n• **Bob** — 1 log · +2 EP"]
    # the bot doesn't get DM leaderboard credit
    assert await db.get_dm_current_week(1) is None

    assert await admin.run_due_autoscans(bot, now + timedelta(hours=2)) == 0     # not due yet
    assert await admin.run_due_autoscans(bot, now + timedelta(hours=6)) == 1


async def test_autoscan_commands(monkeypatch):
    group = _cb(admin, "autoscan")
    add, remove, show = (group.get_command(n).callback for n in ("add", "remove", "list"))
    ch = SimpleNamespace(id=500, name="rook-logs", mention="<#500>")
    report = SimpleNamespace(id=600, name="scan-results", mention="<#600>")
    every_20 = app_commands.Choice(name="20 minutes", value=20)

    inter = _inter(role=11)
    await add(inter, ch, every_20)
    assert "every **20 minutes**" in inter.sent[0] and "No audit channel set" in inter.sent[0]
    assert (await admin.load_autoscans()) == {"500": {"minutes": 20, "last": None, "delete": True}}

    inter = _inter(role=11)
    await add(inter, ch, app_commands.Choice(name="1 hour", value=60), report)
    assert "Results go to <#600>" in inter.sent[0]
    assert (await admin.load_autoscans()) == {"500": {"minutes": 60, "last": None, "delete": True, "report": "600"}}

    inter = _inter(role=11)
    await show(inter)
    assert "<#500> every **1h** → audit channel + <#600> · 🗑️ deletes counted logs" in inter.sent[0]
    inter = _inter(role=11)
    await remove(inter, ch)
    assert await admin.load_autoscans() == {}
    inter = _inter(role=7)
    await add(inter, ch, every_20)
    assert "Only Staff or NCOs" in inter.sent[0]


def test_every_choice_offers_the_usual_intervals():
    labels = [label for label, _ in admin.INTERVALS]
    assert labels[:4] == ["10 minutes", "20 minutes", "30 minutes", "1 hour"] and "24 hours" in labels
    assert admin.interval_minutes({"hours": 6}) == 360          # settings saved before this change
    assert (admin.interval_label(20), admin.interval_label(120)) == ("20 min", "2h")


async def test_autoscan_every_20_minutes_posts_to_its_report_channel_and_never_repeats(monkeypatch):
    rook = rook_sheet(charlie=[["PVT", "Bob", "Bob Jones", "1", "0", "0"]])
    install_sheets(monkeypatch, rook)
    good, unknown = Msg(1, "Username: Bob\nEP: 2"), Msg(2, "Username: Ghost\nEP: 1")
    channel = LogChannel([good, unknown])
    channel.name = "rook-logs"
    posted = []

    class Report:
        async def send(self, text, **kw):
            posted.append(text)

    chans = {channel.id: channel, 600: Report()}
    bot = SimpleNamespace(get_channel=lambda cid: chans.get(cid),
                          user=SimpleNamespace(id=1, bot=True, __str__=lambda s: "Bot"))
    await admin.save_autoscans({str(channel.id): {"minutes": 20, "last": None, "report": "600"}})

    t0 = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
    assert await admin.run_due_autoscans(bot, t0) == 1
    assert len(posted) == 1
    assert "• **Bob** — 1 log · +2 EP" in posted[0] and "⚠️ 1 need a look" in posted[0]
    assert "**❌ Not on the sheet (1)**\n• **Ghost**" in posted[0]

    assert await admin.run_due_autoscans(bot, t0 + timedelta(minutes=10)) == 0    # not due
    assert await admin.run_due_autoscans(bot, t0 + timedelta(minutes=20)) == 1    # due again…
    assert len(posted) == 1                                                       # …but nothing new to say
    assert rook.cell(2, 8) == "3"                                                 # and Bob not counted twice


# ── roster reads the real Ancillary layout ───────────────────────────

async def test_roster_finds_exam_and_scouted_on_the_real_ancillary(monkeypatch):
    from tests.test_real_ancillary import build
    install_sheets(monkeypatch, build())
    by_name = {p["username"]: p for p in await sheets.roster()}
    assert by_name["billyyomom12"]["exam"] is True and by_name["billyyomom12"]["scouted"] is True
    assert by_name["m_egalania"]["exam"] is False and by_name["m_egalania"]["scouted"] is False
    assert by_name["billyyomom12"]["rank"] == "RCT"


# ── deleting counted logs + logging everything to the audit channel ──

class DeletingChannel(LogChannel):
    def __init__(self, messages):
        super().__init__(messages)
        self.name = "rook-logs"
        self.deleted = []

    async def delete_messages(self, messages):
        self.deleted += [m.id for m in messages]
        self._messages = [m for m in self._messages if m not in messages]


async def _autoscan_once(monkeypatch, channel, delete=True, audit_too=True):
    audit, report = [], []

    async def hook(text):
        audit.append(text)

    monkeypatch.setattr(db, "audit_hook", hook)
    if audit_too:
        await db.set_setting(admin.AUDIT_KEY, "900")

    class Report:
        id = 600

        async def send(self, text, **kw):
            report.append(text)

    chans = {channel.id: channel, 600: Report()}
    bot = SimpleNamespace(get_channel=lambda cid: chans.get(cid),
                          user=SimpleNamespace(id=1, bot=True, __str__=lambda s: "Bot"))
    await admin.save_autoscans({str(channel.id): {"minutes": 20, "last": None, "report": "600", "delete": delete}})
    await admin.run_due_autoscans(bot, datetime(2026, 12, 1, 12, tzinfo=timezone.utc))
    return audit, report


async def test_counted_logs_are_deleted_and_problem_logs_kept(monkeypatch):
    install_sheets(monkeypatch, rook_sheet(charlie=[["PVT", "Bob", "Bob Jones", "1", "0", "0"],
                                                    ["PVT", "Locky", "L L", "0", "0", "0"]]))
    await db.ranklock_player("Locky", 1, "NCO")
    good = Msg(1, "Username: Bob\nEP: 2")
    bad = Msg(2, "Username: Ghost\nEP: 1")
    locked = Msg(3, "Username: Locky\nEP: 1")
    old_tick = Msg(4, "Username: Bob\nTP: 1")
    old_tick.reactions.append(SimpleNamespace(emoji="✅", me=True))     # counted by an earlier /scan
    channel = DeletingChannel([good, bad, locked, old_tick])

    audit, report = await _autoscan_once(monkeypatch, channel)

    assert sorted(channel.deleted) == [1, 4]                  # counted ones gone
    assert [m.id for m in channel._messages] == [2, 3]        # went wrong / held back: kept
    text = audit[0]
    assert "• **Bob** — 1 log · +2 EP" in text and "• **Ghost**" in text and "🗑️ **Deleted 2 counted log(s)**" in text
    assert report == audit                                    # report channel gets the same


async def test_delete_can_be_switched_off(monkeypatch):
    install_sheets(monkeypatch, rook_sheet(charlie=[["PVT", "Bob", "Bob Jones", "1", "0", "0"]]))
    channel = DeletingChannel([Msg(1, "Username: Bob\nEP: 2")])
    audit, _ = await _autoscan_once(monkeypatch, channel, delete=False)
    assert channel.deleted == [] and "Deleted" not in audit[0]


async def test_report_channel_that_is_the_audit_channel_isnt_posted_twice(monkeypatch):
    install_sheets(monkeypatch, rook_sheet(charlie=[["PVT", "Bob", "Bob Jones", "1", "0", "0"]]))
    channel = DeletingChannel([Msg(1, "Username: Bob\nEP: 2")])
    await db.set_setting(admin.AUDIT_KEY, "600")
    audit, report = await _autoscan_once(monkeypatch, channel, audit_too=False)
    assert len(audit) == 1 and report == []


async def test_failed_bulk_delete_falls_back_to_one_by_one():
    gone = []

    class M:
        def __init__(self, i):
            self.id = i

        async def delete(self):
            gone.append(self.id)

    class Chan:
        name = "x"

        async def delete_messages(self, msgs):
            raise discord.HTTPException(SimpleNamespace(status=400, reason="old"), "too old")

    assert await admin.delete_counted(Chan(), [M(1), M(2)]) == 2 and gone == [1, 2]
