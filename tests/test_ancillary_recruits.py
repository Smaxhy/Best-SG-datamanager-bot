"""
Ancillary recruits table: empty rows carry defaults (status dropdown, ❌
formula results, 0 points, unticked boxes), checkbox columns sit far to the
right, and there can be another table above it. /addlog must use the nearest
empty row and sorting must close gaps and keep each whole line together.
"""

from services import sheets_service as sheets
from tests.fakes import FakeWorksheet, grid, install_sheets, put_section

HEAD = ["RANK", "USERNAME", "LORE NAME", "EP", "TP", "MP", "STATUS", "QUALIFIED"]
EMPTY = ["RCT", "", "", "0", "0", "0", "Pending", "❌"]   # what an "empty" row really holds


def recruits(players, label="RECRUITS", rows=16, staff_above=False):
    values = grid(rows, 30)
    top = 1
    if staff_above:
        put_section(values, 1, 1, ["RANK", "USERNAME", "LORE NAME", "EP", "TP", "MP"],
                    [["LCPL", "staff1", "S S", "0", "0", "0"], ["", "", "", "", "", ""]])
        top = 6
    values[top - 1][1] = label
    put_section(values, top, 1, HEAD, players)
    # EXAM / SCOUTED far to the right, after blank spacer columns (cols 14, 15)
    values[top][14], values[top][15] = "EXAM", "SCOUTED"
    for i, p in enumerate(players, start=top + 1):
        values[i][14] = "TRUE" if p[1] in ("ex1",) else "FALSE"
        values[i][15] = "TRUE" if p[1] in ("sc1",) else "FALSE"
    return FakeWorksheet("[C] ANCILLARY", values), top


def names(ws, top, n):
    return [ws.cell(r, 2) for r in range(top + 1, top + 1 + n)]


async def test_addlog_uses_the_nearest_empty_row_despite_defaults(monkeypatch):
    ws, top = recruits([["RCT", "a", "A A", "1", "0", "0", "Active", "✅"], EMPTY, EMPTY,
                        ["RCT", "b", "B B", "2", "0", "0", "Active", "✅"]])
    install_sheets(monkeypatch, ws)
    msg = await sheets.add_player_to_sheet("newbie", "N N", "[C] ANCILLARY")
    assert f"(row {top + 3})" in msg                      # first empty row, right under "a"
    assert names(ws, top, 4) == ["a", "newbie", "b", ""]  # gap closed by the sort


async def test_sort_closes_gaps_when_empty_rows_have_defaults(monkeypatch):
    ws, top = recruits([["PVT", "a", "A A", "1", "0", "0", "Active", "✅"], EMPTY, EMPTY,
                        ["LCPL", "b", "B B", "2", "0", "0", "Active", "✅"], EMPTY,
                        ["RCT", "c", "C C", "3", "1", "0", "Active", "✅"]])
    install_sheets(monkeypatch, ws)
    await sheets.sort_ranks()
    assert names(ws, top, 6) == ["b", "a", "c", "", "", ""]
    # c's whole line moved: points AND the far-right checkboxes
    assert [ws.cell(top + 3, c) for c in (1, 2, 3, 4, 5)] == ["RCT", "c", "C C", "3", "1"]


async def test_far_right_checkboxes_move_with_their_player(monkeypatch):
    ws, top = recruits([["RCT", "ex1", "E E", "0", "0", "0", "Active", "✅"],
                        ["PVT", "sc1", "S S", "0", "0", "0", "Active", "✅"]])
    install_sheets(monkeypatch, ws)
    await sheets.sort_ranks()
    assert names(ws, top, 2) == ["sc1", "ex1"]
    assert (ws.cell(top + 1, 14), ws.cell(top + 1, 15)) == ("FALSE", "TRUE")   # sc1's boxes
    assert (ws.cell(top + 2, 14), ws.cell(top + 2, 15)) == ("TRUE", "FALSE")   # ex1's boxes


async def test_exam_header_far_right_is_recognised(monkeypatch):
    ws, top = recruits([["RCT", "a", "A A", "0", "0", "0", "Active", "✅"]])
    section = sheets._find_table_sections(ws.values)[0]
    assert section["headers"]["EXAM"] == 14 and section["span"][1] >= 15


async def test_new_recruit_goes_in_the_recruits_table_not_the_one_above(monkeypatch):
    ws, top = recruits([["RCT", "a", "A A", "0", "0", "0", "Active", "✅"], EMPTY], staff_above=True)
    install_sheets(monkeypatch, ws)
    await sheets.add_player_to_sheet("newbie", "N N", "[C] ANCILLARY")
    assert names(ws, top, 2) == ["a", "newbie"]
    assert ws.cell(3, 2) == ""            # staff table's empty row untouched


async def test_real_banner_row_still_stays_put(monkeypatch):
    ws, top = recruits([["RCT", "a", "A A", "0", "0", "0", "Active", "✅"],
                        ["AWAITING EXAM", "", "", "", "", "", "", ""],
                        ["PVT", "b", "B B", "0", "0", "0", "Active", "✅"]])
    install_sheets(monkeypatch, ws)
    await sheets.sort_ranks()
    assert [ws.cell(r, 1) for r in range(top + 1, top + 4)] == ["PVT", "AWAITING EXAM", "RCT"]


def test_row_kinds():
    sec = {"headers": {"RANK": 1, "USERNAME": 2, "LORE NAME": 3, "EP": 4}, "span": (1, 8), "username_col": 2}
    assert sheets._row_kind(["", "RCT", "", "", "0", "Pending"], sec) == "free"
    assert sheets._row_kind(["", "", "", "Lore Only"], sec) == "player"
    assert sheets._row_kind(["", "LANCE CORPORALS", "", ""], sec) == "banner"
    assert sheets._row_kind(["", "", "x", ""], sec) == "player"
