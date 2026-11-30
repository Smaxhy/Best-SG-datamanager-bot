"""/repairsheet sorts every roster table LCPL → PFC → PVT → RCT and says what it did."""

from types import SimpleNamespace

import discord
import pytest
from discord import app_commands

from commands import repairsheet
from services import sheets_service as sheets
from tests.fakes import ancillary_sheet, bastion_sheet, install_sheets, rook_sheet


def _names(ws, col, rows):
    return [ws.cell(r, col) for r in rows]


async def test_sorts_each_table_highest_rank_first(monkeypatch):
    rook = rook_sheet(
        charlie=[["RCT", "r1", "", "0", "0", "0"], ["LCPL", "l1", "", "0", "0", "0"],
                 ["PVT", "v1", "", "0", "0", "0"], ["PFC", "f1", "", "0", "0", "0"]],
        delta=[["PVT", "dv", "", "0", "0", "0"], ["PFC", "df", "", "0", "0", "0"]],
    )
    for c in range(5, 11):
        rook.formats[(3, c)] = "lcpl row style"   # l1's row is styled — it must travel with l1
    install_sheets(monkeypatch, rook)

    result = await sheets.repair_rank_order()

    assert result == {"[D] ROOK": [("G2", "sorted"), ("P2", "sorted")]}
    assert _names(rook, 6, range(2, 6)) == ["l1", "f1", "v1", "r1"]
    assert _names(rook, 5, range(2, 6)) == ["LCPL", "PFC", "PVT", "RCT"]
    assert _names(rook, 15, range(2, 4)) == ["df", "dv"]
    assert rook.formats[(2, 5)] == "lcpl row style"


async def test_ranks_are_compared_case_insensitively_and_blank_goes_last(monkeypatch):
    rook = rook_sheet(charlie=[["", "norank", "", "0", "0", "0"], ["pvt", "v", "", "0", "0", "0"],
                               ["lcpl", "l", "", "0", "0", "0"]])
    install_sheets(monkeypatch, rook)
    await sheets.repair_rank_order()
    assert _names(rook, 6, range(2, 5)) == ["l", "v", "norank"]


async def test_tables_already_in_order_are_not_touched(monkeypatch):
    rook = rook_sheet(charlie=[["LCPL", "a", "", "0", "0", "0"], ["PVT", "b", "", "0", "0", "0"]])
    install_sheets(monkeypatch, rook)
    assert await sheets.repair_rank_order() == {"[D] ROOK": [("G2", "already sorted")]}
    assert rook.sort_calls == []


async def test_gap_between_players_gets_closed(monkeypatch):
    rook = rook_sheet(charlie=[["LCPL", "a", "", "0", "0", "0"], ["", "", "", "", "", ""],
                               ["PVT", "b", "", "0", "0", "0"]])
    install_sheets(monkeypatch, rook)
    assert (await sheets.repair_rank_order())["[D] ROOK"] == [("G2", "sorted")]
    assert _names(rook, 6, range(2, 5)) == ["a", "b", ""]


async def test_unsafe_tables_are_skipped_and_explained(monkeypatch):
    rook = rook_sheet(charlie=[["PVT", "a", "", "0", "0", "0"], ["LANCE CORPORALS", "", "", "", "", ""],
                               ["LCPL", "b", "", "0", "0", "0"]])
    bastion = bastion_sheet(alpha=[["RCT", "x", "", "0", "0", "0"], ["SGT", "y", "", "0", "0", "0"]])
    install_sheets(monkeypatch, rook, bastion)

    result = await sheets.repair_rank_order()

    (rook_out,) = result["[D] ROOK"]
    assert rook_out[1].startswith("skipped: row 4") and _names(rook, 6, (2, 4)) == ["a", "b"]
    (bastion_out,) = result["[D] BASTION"]
    assert "SGT" in bastion_out[1] and _names(bastion, 6, (2, 3)) == ["x", "y"]


async def test_sheets_refusing_the_sort_is_reported(monkeypatch):
    rook = rook_sheet(charlie=[["RCT", "a", "", "0", "0", "0"], ["LCPL", "b", "", "0", "0", "0"]])
    install_sheets(monkeypatch, rook)

    async def refuse(*a, **k):
        raise RuntimeError("You can't sort a range containing merged cells")

    monkeypatch.setattr(sheets, "_sort_range", refuse)
    ((_, outcome),) = (await sheets.repair_rank_order())["[D] ROOK"]
    assert outcome.startswith("failed") and "merged" in outcome
    assert _names(rook, 6, (2, 3)) == ["a", "b"]


async def test_ancillary_table_is_sorted_too(monkeypatch):
    install_sheets(monkeypatch, ancillary_sheet(players=[["RCT", "a", "", "0", "0", "0", "", ""],
                                                         ["PFC", "b", "", "0", "0", "0", "", ""]]))
    # Ancillary has RANK + EP, so it's sorted too
    assert (await sheets.repair_rank_order())["[C] ANCILLARY"] == [("C2", "sorted")]


# ── the command ──────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def _db(fresh_db):
    yield


class FakeResponse:
    def __init__(self):
        self.messages = []

    async def send_message(self, content=None, **kwargs):
        self.messages.append(content)

    async def defer(self, **kwargs):
        pass


class FakeFollowup:
    def __init__(self):
        self.sent = []

    async def send(self, content=None, **kwargs):
        self.sent.append(content)


def _interaction():
    return SimpleNamespace(
        guild=object(),
        user=SimpleNamespace(id=42, roles=[SimpleNamespace(id=7)]),
        response=FakeResponse(), followup=FakeFollowup(),
        channel=SimpleNamespace(name="commands"),
    )


@pytest.fixture
def callback(monkeypatch):
    monkeypatch.setattr(repairsheet.has_required_role.__globals__["config"], "DATA_MANAGER_ROLE_ID", 7)
    client = discord.Client(intents=discord.Intents.none())
    tree = app_commands.CommandTree(client)
    repairsheet.register(tree, client)
    return tree.get_command("repairsheet").callback


async def test_command_sorts_by_default_and_reports(callback, monkeypatch):
    rook = rook_sheet(charlie=[["RCT", "r", "", "0", "0", "0"], ["LCPL", "l", "", "0", "0", "0"]],
                      delta=[["PVT", "d", "", "0", "0", "0"], ["SGT", "s", "", "0", "0", "0"]])
    install_sheets(monkeypatch, rook)
    inter = _interaction()
    await callback(inter)
    out = inter.followup.sent[-1]
    assert "↕️ **[D] ROOK** — sorted by rank: table at G2" in out
    assert "⏭️ **[D] ROOK** table at P2 not sorted — ranks the bot doesn't know (SGT)" in out
    assert _names(rook, 6, (2, 3)) == ["l", "r"]


async def test_command_can_skip_sorting(callback, monkeypatch):
    rook = rook_sheet(charlie=[["RCT", "r", "", "0", "0", "0"], ["LCPL", "l", "", "0", "0", "0"]])
    install_sheets(monkeypatch, rook)
    await callback(_interaction(), sort_ranks=False)
    assert rook.sort_calls == [] and _names(rook, 6, (2, 3)) == ["r", "l"]
