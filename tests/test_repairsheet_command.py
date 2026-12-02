"""/repairsheet: Ancillary, Rook and Bastion only — fix types, sort by rank, close gaps."""

from types import SimpleNamespace

import discord
import pytest
from discord import app_commands

from commands import repairsheet
from services import sheets_service as sheets
from tests.fakes import FakeWorksheet, ancillary_sheet, grid, install_sheets, put_section, rook_sheet


@pytest.fixture(autouse=True)
def _db(fresh_db):
    yield


def _medical():
    values = grid(6, 12)
    put_section(values, 1, 1, ["RANK", "USERNAME", "LORE NAME", "EP", "TP", "MP", "EXAM"],
                [["RCT", "m1", "", "1", "0", "0", "TRUE"], ["", "", "", "", "", "", ""],
                 ["LCPL", "m2", "", "2", "0", "0", "FALSE"]])
    return FakeWorksheet("[U] MEDICAL", values)


async def _run(monkeypatch, *tabs, **options):
    monkeypatch.setattr(repairsheet.has_required_role.__globals__["config"], "DATA_MANAGER_ROLE_ID", 7)
    install_sheets(monkeypatch, *tabs)
    sent = []

    async def send(content=None, **kw):
        sent.append(content)

    async def noop(**kw):
        pass

    inter = SimpleNamespace(
        guild=object(), user=SimpleNamespace(id=1, roles=[SimpleNamespace(id=7)]),
        response=SimpleNamespace(defer=noop), followup=SimpleNamespace(send=send),
        channel=SimpleNamespace(name="cmds"),
    )
    client = discord.Client(intents=discord.Intents.none())
    tree = app_commands.CommandTree(client)
    repairsheet.register(tree, client)
    await tree.get_command("repairsheet").callback(inter, **options)
    return "\n".join(sent)


async def test_fixes_types_then_sorts_and_closes_gaps(monkeypatch):
    anc = ancillary_sheet(players=[
        ["RCT", "low", "L L", "1", "0", "0", "TRUE", ""],      # text "TRUE" from the old bug
        ["", "", "", "", "", "", "", ""],
        ["PVT", "high", "H H", "5", "2", "0", "", "TRUE"],
    ])
    out = await _run(monkeypatch, anc)

    assert [anc.cell(r, 2) for r in (2, 3, 4)] == ["high", "low", ""]
    assert anc.typed[(3, 7)] is True                     # low's tick fixed AND moved with them
    assert "checkbox/number cell" in out and "↕️ **[C] ANCILLARY**" in out


async def test_other_tabs_are_never_touched(monkeypatch):
    med = _medical()
    rook = rook_sheet(charlie=[["RCT", "r", "", "0", "0", "0"], ["LCPL", "l", "", "0", "0", "0"]])
    out = await _run(monkeypatch, rook, med, formatting=True)

    assert med.update_calls == [] and med.format_copies == []
    assert [med.cell(r, 2) for r in (2, 3, 4)] == ["m1", "", "m2"]
    assert "MEDICAL" not in out
    assert [rook.cell(r, 6) for r in (2, 3)] == ["l", "r"]


async def test_tidy_sheet_reports_nothing_to_do(monkeypatch):
    rook = rook_sheet(charlie=[["LCPL", "l", "", "0", "0", "0"], ["RCT", "r", "", "0", "0", "0"]])
    for r, c in ((2, 8), (2, 9), (2, 10), (3, 8), (3, 9), (3, 10)):
        rook.typed[(r, c)] = 0
    out = await _run(monkeypatch, rook)
    assert "all the right type" in out and "already in order" in out
    assert rook.update_calls == []
