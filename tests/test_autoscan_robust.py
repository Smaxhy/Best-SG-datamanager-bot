"""Auto-scan: settings changed during a run stick; every run's outcome is visible; /autoscan run."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from commands import admin
from services import database_service as db
from tests.fakes import install_sheets, rook_sheet
from tests.test_features_batch2 import DeletingChannel, _cb, _inter
from tests.test_fixes_batch1 import Msg
from commands import scan as scan_cmd

NOW = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _setup(fresh_db, monkeypatch):
    monkeypatch.setattr(scan_cmd.config, "STAFF_ROLE_ID", 11)
    monkeypatch.setattr(db, "audit_hook", None)
    scan_cmd._scans_running.clear()
    yield


def _bot(channel):
    async def fetch(cid):
        raise admin.discord.NotFound(SimpleNamespace(status=404, reason="x"), "gone")

    return SimpleNamespace(get_channel=lambda cid: channel if channel and cid == channel.id else None,
                           fetch_channel=fetch, user=SimpleNamespace(id=1, bot=True, __str__=lambda s: "Bot"))


async def test_removing_a_channel_during_a_run_doesnt_bring_it_back(monkeypatch):
    install_sheets(monkeypatch, rook_sheet(charlie=[["PVT", "Bob", "Bob Jones", "1", "0", "0"]]))
    channel = DeletingChannel([Msg(1, "Username: Bob\nEP: 2")])
    await admin.save_autoscans({str(channel.id): {"minutes": 20, "last": None}})
    real_run = admin.run_scan

    async def run_and_remove(ch, user):
        await admin.save_autoscans({})            # someone runs /autoscan remove meanwhile
        return await real_run(ch, user)

    monkeypatch.setattr(admin, "run_scan", run_and_remove)
    await admin.run_due_autoscans(_bot(channel), NOW)
    assert await admin.load_autoscans() == {}


async def test_changing_the_interval_during_a_run_sticks(monkeypatch):
    install_sheets(monkeypatch, rook_sheet())
    channel = DeletingChannel([])
    await admin.save_autoscans({str(channel.id): {"minutes": 20, "last": None}})
    real_run = admin.run_scan

    async def run_and_change(ch, user):
        await admin.save_autoscans({str(channel.id): {"minutes": 60, "last": None}})
        return await real_run(ch, user)

    monkeypatch.setattr(admin, "run_scan", run_and_change)
    await admin.run_due_autoscans(_bot(channel), NOW)
    cfg = (await admin.load_autoscans())[str(channel.id)]
    assert cfg["minutes"] == 60 and cfg["last"] == NOW.isoformat() and cfg["status"] == "nothing new"


async def test_each_run_records_what_it_did_and_list_shows_it(monkeypatch):
    install_sheets(monkeypatch, rook_sheet(charlie=[["PVT", "Bob", "Bob Jones", "1", "0", "0"]]))
    channel = DeletingChannel([Msg(1, "Username: Bob\nEP: 2"), Msg(2, "Username: Ghost\nEP: 1")])
    await admin.save_autoscans({str(channel.id): {"minutes": 20, "last": None, "delete": True}})
    await admin.run_due_autoscans(_bot(channel), NOW)
    assert (await admin.load_autoscans())[str(channel.id)]["status"] == "credited 1, 1 new to look at, deleted 1"
    inter = _inter(role=11)
    await _cb(admin, "autoscan").get_command("list").callback(inter)
    assert "last run" in inter.sent[0] and ": credited 1, 1 new to look at, deleted 1" in inter.sent[0]


async def test_a_failing_auto_scan_says_why(monkeypatch):
    install_sheets(monkeypatch, rook_sheet())
    channel = DeletingChannel([])
    posted = []

    async def hook(text):
        posted.append(text)

    async def broken(ch, user):
        raise RuntimeError("Google said 429 Too Many Requests")

    monkeypatch.setattr(db, "audit_hook", hook)
    monkeypatch.setattr(admin, "run_scan", broken)
    await admin.save_autoscans({str(channel.id): {"minutes": 20, "last": None}})
    await admin.run_due_autoscans(_bot(channel), NOW)
    assert "failed: RuntimeError: Google said 429" in posted[0]
    assert (await admin.load_autoscans())[str(channel.id)]["status"].startswith("failed — RuntimeError")


async def test_a_channel_the_bot_cant_see_is_reported(monkeypatch):
    posted = []

    async def hook(text):
        posted.append(text)

    monkeypatch.setattr(db, "audit_hook", hook)
    await admin.save_autoscans({"777": {"minutes": 20, "last": None}})
    await admin.run_due_autoscans(_bot(None), NOW)
    assert "can't see <#777>" in posted[0]
    assert (await admin.load_autoscans())["777"]["status"] == "can't see the channel"


async def test_autoscan_run_now_shows_the_result(monkeypatch):
    install_sheets(monkeypatch, rook_sheet(charlie=[["PVT", "Bob", "Bob Jones", "1", "0", "0"]]))
    channel = DeletingChannel([Msg(1, "Username: Bob\nEP: 2")])
    channel.mention = "<#500>"
    await admin.save_autoscans({str(channel.id): {"minutes": 20, "last": None, "delete": True}})
    inter = _inter(role=11)
    inter.client = _bot(channel)
    await _cb(admin, "autoscan").get_command("run").callback(inter, channel)
    out = "\n".join(inter.sent)
    assert "ran now — credited 1, deleted 1" in out and "• **Bob** — 1 log · +2 EP" in out
    assert (await admin.load_autoscans())[str(channel.id)]["status"] == "credited 1, deleted 1"

    # run again: nothing new → shows the full picture rather than nothing
    inter = _inter(role=11)
    inter.client = _bot(channel)
    await _cb(admin, "autoscan").get_command("run").callback(inter, channel)
    assert "nothing new" in inter.sent[0]
