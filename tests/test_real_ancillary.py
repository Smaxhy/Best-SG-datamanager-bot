"""
Built from screenshots of the real Ancillary tab:
  F = NO/YES dropdown (no recognised header)   G = USERNAME   H = LORE NAME
  I/J/K = EP/TP/MP  (L = hidden half of merged K:L)   M = EXAM checkbox
  N = Unscouted/Scouted dropdown (header the bot doesn't know)
No rank column. Empty rows still hold NO / 0 / ☐ / Unscouted. There are gaps
(rows 105, 108) and a player (Asael Kriess) stranded far below the rest.
"""

import pytest

from services import sheets_service as sheets
from tests.fakes import FakeWorksheet, grid, install_sheets

F, G, H, I, J, K, L, M, N = 5, 6, 7, 8, 9, 10, 11, 12, 13
HEADER = 2   # 0-based row of the header


def build(f_header="PROMOTABLE", n_header="SCOUT STATUS"):
    values = grid(40, 16)
    hdr = values[HEADER]
    hdr[F], hdr[G], hdr[H], hdr[I], hdr[J], hdr[K], hdr[M], hdr[N] = (
        f_header, "USERNAME", "LORE NAME", "EP", "TP", "MP", "EXAM", n_header)

    def player(r, user, lore, ep, tp, mp="0", promo="NO", exam="FALSE", scout="Unscouted"):
        row = values[r]
        row[F], row[G], row[H], row[I], row[J], row[K], row[M], row[N] = promo, user, lore, ep, tp, mp, exam, scout

    def empty(r, scout="Unscouted"):
        values[r][F], values[r][K], values[r][M], values[r][N] = "NO", "0", "FALSE", scout

    player(3, "guizinhoProzao", "Nero", "1", "1", exam="TRUE")
    player(4, "billyyomom12", "Kayn", "4", "2", promo="YES", exam="TRUE", scout="Scouted")
    empty(5)                                                    # gap (like row 105)
    player(6, "m_egalania", "Enri Quartz", "1", "1")
    empty(7)                                                    # gap (like row 108)
    player(8, "Neurosect", "Gunar Förscher", "1", "0")
    player(9, "yjh", "Oswen Veritas", "0", "0", scout="")       # lost its Unscouted
    for r in range(10, 20):
        empty(r)                                                # template rows (117–133)
    for r in range(20, 24):
        empty(r, scout="")                                      # below the template: no dropdown
    player(24, "Kvttyism", "Asael Kriess", "1", "1", scout="")  # stranded (row 134)
    for r in range(25, 28):
        empty(r, scout="")
    return FakeWorksheet("[C] ANCILLARY", values)


def users(ws, rows):
    return [ws.cell(r, G) for r in rows]


@pytest.mark.parametrize("f_header", ["PROMOTABLE", ""])
def test_whole_line_includes_the_unlabelled_dropdowns(f_header):
    ws = build(f_header=f_header)
    (section,) = sheets._find_table_sections(ws.values)
    assert section["span"] == (F, N)     # F … N, across the merged K:L


async def test_repairsheet_closes_every_gap_and_brings_asael_up(monkeypatch):
    ws = build()
    install_sheets(monkeypatch, ws)

    result = await sheets.sort_ranks()

    assert result["[C] ANCILLARY"][0][1].startswith("sorted")
    assert users(ws, range(3, 9)) == ["guizinhoProzao", "billyyomom12", "m_egalania",
                                      "Neurosect", "yjh", "Kvttyism"]
    assert all(ws.cell(r, G) == "" for r in range(9, 28))


async def test_each_players_own_values_move_with_them(monkeypatch):
    ws = build()
    install_sheets(monkeypatch, ws)
    await sheets.sort_ranks()

    def line(r):
        return [ws.cell(r, c) for c in (F, G, H, I, J, K, M, N)]

    assert line(4) == ["YES", "billyyomom12", "Kayn", "4", "2", "0", "TRUE", "Scouted"]
    assert line(5) == ["NO", "m_egalania", "Enri Quartz", "1", "1", "0", "FALSE", "Unscouted"]
    assert line(7)[1:3] == ["yjh", "Oswen Veritas"] and line(7)[7] == ""
    assert line(8)[1:3] == ["Kvttyism", "Asael Kriess"]


async def test_rows_left_behind_get_the_tables_defaults(monkeypatch):
    ws = build()
    install_sheets(monkeypatch, ws)
    await sheets.sort_ranks()
    # Oswen's old row (9) is now an empty slot: names and points cleared, NO kept;
    # its Unscouted was already missing, so none is invented
    assert [ws.cell(9, c) for c in (F, G, H, I, J, K, N)] == ["NO", "", "", "", "", "0", ""]
    # template rows further down are untouched
    assert [ws.cell(12, c) for c in (F, G, K, N)] == ["NO", "", "0", "Unscouted"]
    # Asael's old row was below the template: names gone, no Unscouted invented there
    assert [ws.cell(24, c) for c in (F, G, H, N)] == ["NO", "", "", ""]


async def test_addlog_fills_the_first_gap(monkeypatch):
    ws = build()
    install_sheets(monkeypatch, ws)
    msg = await sheets.add_player_to_sheet("newbie", "New Recruit", "[C] ANCILLARY")
    assert "(row 6)" in msg                         # first empty row = the gap under Kayn
    # then the table is tidied: no gaps, newbie kept in place
    assert users(ws, range(3, 10)) == ["guizinhoProzao", "billyyomom12", "newbie", "m_egalania",
                                       "Neurosect", "yjh", "Kvttyism"]
    assert ws.cell(5, F) == "NO" and ws.cell(5, N) == "Unscouted"


async def test_running_it_twice_changes_nothing_more(monkeypatch):
    ws = build()
    install_sheets(monkeypatch, ws)
    await sheets.sort_ranks()
    before = [row[:] for row in ws.values]
    assert (await sheets.sort_ranks())["[C] ANCILLARY"] == [("G3", "already sorted")]
    assert ws.values == before
