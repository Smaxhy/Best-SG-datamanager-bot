"""
/sortranks: Rook, Bastion and Ancillary only. LCPL → PFC → PVT → RCT, empty
rows filled by moving players up, each player's whole line moving together.
Also runs automatically after promotions and transfers.
"""

from types import SimpleNamespace

import discord
import pytest
from discord import app_commands

from commands import sortranks
from services import sheets_service as sheets
from tests.fakes import FakeWorksheet, ancillary_sheet, bastion_sheet, grid, install_sheets, put_section, rook_sheet

BLANK = ["", "", "", "", "", "", "", ""]


def col(ws, c, rows):
    return [ws.cell(r, c) for r in rows]


async def test_ancillary_gaps_close_and_whole_lines_move_up(monkeypatch):
    anc = ancillary_sheet(players=[
        ["RCT", "first", "F F", "1", "0", "0", "TRUE", ""],
        BLANK,
        BLANK,
        ["RCT", "second", "S S", "3", "2", "1", "", "TRUE"],
        BLANK,
        ["RCT", "third", "T T", "5", "0", "0", "", ""],
    ], rows=12)
    install_sheets(monkeypatch, anc)

    result = await sheets.sort_ranks()

    assert result == {"[C] ANCILLARY": [("C2", "sorted (2 rows moved)")]}
    assert col(anc, 2, range(2, 8)) == ["first", "second", "third", "", "", ""]
    # second's whole line moved from row 6 to row 3: lore, points, both checkboxes
    assert [anc.cell(3, c) for c in range(1, 9)] == ["RCT", "second", "S S", "3", "2", "1", "", "TRUE"]
    assert [anc.cell(4, c) for c in range(1, 7)] == ["RCT", "third", "T T", "5", "0", "0"]
    # old rows emptied
    assert [anc.cell(5, c) for c in range(2, 7)] == ["", "", "", "", ""]
    assert (anc.typed[(3, 4)], anc.typed[(3, 5)], anc.typed[(3, 8)]) == (3, 2, True)


async def test_highest_rank_first_and_same_rank_keeps_its_order(monkeypatch):
    rook = rook_sheet(charlie=[
        ["RCT", "r1", "", "0", "0", "0"], ["PVT", "v1", "", "0", "0", "0"], ["LCPL", "l1", "", "0", "0", "0"],
        ["PVT", "v2", "", "0", "0", "0"], ["PFC", "f1", "", "0", "0", "0"], ["RCT", "r2", "", "0", "0", "0"],
    ], rows=12)
    install_sheets(monkeypatch, rook)
    await sheets.sort_ranks()
    assert col(rook, 6, range(2, 8)) == ["l1", "f1", "v1", "v2", "r1", "r2"]
    assert col(rook, 5, range(2, 8)) == ["LCPL", "PFC", "PVT", "PVT", "RCT", "RCT"]


async def test_only_rook_bastion_and_ancillary_are_touched(monkeypatch):
    rook = rook_sheet(charlie=[["RCT", "r", "", "0", "0", "0"], ["PFC", "f", "", "0", "0", "0"]])
    bastion = bastion_sheet(bravo=[["PVT", "v", "", "0", "0", "0"], ["LCPL", "l", "", "0", "0", "0"]])
    med_values = grid(6, 10)
    put_section(med_values, 1, 1, ["RANK", "USERNAME", "LORE NAME", "EP", "TP", "MP"],
                [["RCT", "m1", "", "0", "0", "0"], ["LCPL", "m2", "", "0", "0", "0"]])
    medical = FakeWorksheet("[U] MEDICAL", med_values)
    install_sheets(monkeypatch, rook, bastion, ancillary_sheet(), medical)

    result = await sheets.sort_ranks()

    assert set(result) == {"[D] ROOK", "[D] BASTION", "[C] ANCILLARY"}
    assert col(rook, 6, (2, 3)) == ["f", "r"]
    assert col(bastion, 15, (2, 3)) == ["l", "v"]
    assert col(medical, 2, (2, 3)) == ["m1", "m2"] and medical.update_calls == []


async def test_unknown_ranks_stay_on_top_blank_rank_goes_last(monkeypatch):
    rook = rook_sheet(charlie=[["", "norank", "", "0", "0", "0"], ["PVT", "v", "", "0", "0", "0"],
                               ["SGT", "sarge", "", "0", "0", "0"], ["LCPL", "l", "", "0", "0", "0"]])
    install_sheets(monkeypatch, rook)
    await sheets.sort_ranks()
    assert col(rook, 6, range(2, 6)) == ["sarge", "l", "v", "norank"]


async def test_rank_column_found_even_without_a_rank_header(monkeypatch):
    values = grid(8, 12)
    put_section(values, 1, 1, ["", "USERNAME", "LORE NAME", "EP", "TP", "MP"],
                [["RCT", "r", "R R", "1", "0", "0"], ["LCPL", "l", "L L", "2", "0", "0"]])
    anc = FakeWorksheet("[C] ANCILLARY", values)
    install_sheets(monkeypatch, anc)
    await sheets.sort_ranks()
    assert [anc.cell(2, c) for c in range(1, 5)] == ["LCPL", "l", "L L", "2"]


async def test_extra_columns_move_but_formula_columns_stay(monkeypatch):
    values = grid(8, 12)
    put_section(values, 1, 1, ["RANK", "USERNAME", "LORE NAME", "EP", "TP", "MP", "NOTES", "TOTAL"],
                [["RCT", "r", "R R", "1", "0", "0", "r's note", "1"],
                 ["PFC", "f", "F F", "2", "0", "0", "f's note", "2"]])
    anc = FakeWorksheet("[C] ANCILLARY", values)
    anc.typed[(2, 8)], anc.typed[(3, 8)] = "=E3+F3", "=E4+F4"     # TOTAL is a formula per row
    install_sheets(monkeypatch, anc)
    await sheets.sort_ranks()
    assert [anc.cell(2, c) for c in (2, 7)] == ["f", "f's note"]
    assert anc.typed[(2, 8)] == "=E3+F3"                        # formula left in place
    assert not any(c.col == 9 for call in anc.update_calls for c in call)


async def test_banner_rows_stay_put(monkeypatch):
    rook = rook_sheet(charlie=[["RCT", "r", "", "0", "0", "0"], ["LANCE CORPORALS", "", "", "", "", ""],
                               ["LCPL", "l", "", "0", "0", "0"]])
    install_sheets(monkeypatch, rook)
    await sheets.sort_ranks()
    assert col(rook, 5, (2, 3, 4)) == ["LCPL", "LANCE CORPORALS", "RCT"]
    assert col(rook, 6, (2, 4)) == ["l", "r"]


async def test_already_sorted_writes_nothing(monkeypatch):
    rook = rook_sheet(charlie=[["LCPL", "l", "", "0", "0", "0"], ["RCT", "r", "", "0", "0", "0"]])
    install_sheets(monkeypatch, rook)
    assert await sheets.sort_ranks() == {"[D] ROOK": [("G2", "already sorted")]}
    assert rook.update_calls == []


async def test_moved_rows_take_the_tables_style(monkeypatch):
    rook = rook_sheet(charlie=[["PVT", f"p{i}", "", "0", "0", "0"] for i in range(4)]
                      + [BLANK[:6], ["LCPL", "late", "", "0", "0", "0"]], rows=12)
    for r in range(2, 6):
        rook.formats[(r, 6)] = "styled"
    install_sheets(monkeypatch, rook)
    await sheets.sort_ranks()
    assert col(rook, 6, range(2, 7)) == ["late", "p0", "p1", "p2", "p3"]
    assert all(rook.formats.get((r, 6)) == "styled" for r in range(2, 7))


# ── automatic ─────────────────────────────────────────────────────────

async def test_transfer_out_of_ancillary_closes_the_gap(monkeypatch):
    rook = rook_sheet(charlie=[["PVT", "c1", "", "0", "0", "0"]])
    anc = ancillary_sheet(players=[["RCT", "a1", "A A", "1", "0", "0", "", ""],
                                   ["RCT", "mover", "M M", "5", "2", "0", "TRUE", "TRUE"],
                                   ["RCT", "a3", "C C", "3", "1", "0", "TRUE", ""]])
    install_sheets(monkeypatch, rook, anc)
    await sheets.transfer_player(await sheets.find_player("mover"), "[D] ROOK", "Charlie", "PVT")
    assert col(anc, 2, (2, 3, 4)) == ["a1", "a3", ""]
    assert [anc.cell(3, c) for c in range(2, 7)] == ["a3", "C C", "3", "1", "0"]
    assert col(rook, 6, (2, 3)) == ["c1", "mover"]


async def test_promotion_moves_the_whole_line_up(monkeypatch):
    rook = rook_sheet(charlie=[["PFC", "f", "F F", "0", "0", "0"], ["PVT", "riser", "R R", "12", "6", "0"]])
    install_sheets(monkeypatch, rook)
    await sheets.promote_rank(await sheets.find_player("riser"), "PFC", force=True)
    await sheets.promote_rank(await sheets.find_player("riser"), "LCPL", force=True)
    assert [rook.cell(2, c) for c in range(5, 11)] == ["LCPL", "riser", "R R", "12", "6", "0"]
    assert col(rook, 6, (3,)) == ["f"]


async def test_medical_promotion_is_not_sorted(monkeypatch):
    values = grid(6, 10)
    put_section(values, 1, 1, ["RANK", "USERNAME", "LORE NAME", "EP", "TP", "MP"],
                [["PVT", "m1", "", "0", "0", "0"], ["PVT", "m2", "", "0", "0", "0"]])
    med = FakeWorksheet("[U] MEDICAL", values)
    install_sheets(monkeypatch, med)
    await sheets.promote_rank(await sheets.find_player("m2"), "LCPL", force=True)
    assert col(med, 2, (2, 3)) == ["m1", "m2"]


# ── command ──────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def _db(fresh_db):
    yield


def test_report_lines():
    lines = sortranks.format_results({
        "[D] ROOK": [("G5", "sorted (3 rows moved)"), ("P5", "already sorted")],
        "[C] ANCILLARY": [("C3", "skipped: couldn't find the rank column")],
        "[D] BASTION": [],
    })
    assert lines == [
        "↕️ **[D] ROOK** table at G5 — sorted (3 rows moved)",
        "✅ **[D] ROOK** table at P5 — already in order",
        "⏭️ **[C] ANCILLARY** table at C3 — couldn't find the rank column",
        "⚪ **[D] BASTION** — no player tables found",
    ]


async def test_command_runs_and_replies(monkeypatch):
    monkeypatch.setattr(sortranks.has_required_role.__globals__["config"], "DATA_MANAGER_ROLE_ID", 7)
    rook = rook_sheet(charlie=[["RCT", "r", "", "0", "0", "0"], ["LCPL", "l", "", "0", "0", "0"]])
    install_sheets(monkeypatch, rook)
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
    sortranks.register(tree, client)
    await tree.get_command("sortranks").callback(inter)
    assert "↕️ **[D] ROOK** table at G2 — sorted (2 rows moved)" in sent[-1]
    assert col(rook, 6, (2, 3)) == ["l", "r"]
