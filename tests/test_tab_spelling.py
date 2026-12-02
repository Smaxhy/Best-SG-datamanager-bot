"""The Ancillary tab may be spelled 'Ancilliary' — it must still be found, sorted and repaired."""

import pytest

from services import sheets_service as sheets
from tests.fakes import FakeWorksheet, grid, install_sheets, put_section

TABS = ["[D] ROOK", "[D] BASTION", "[C] Ancilliary", "[U] MEDICAL", "COMMAND"]


@pytest.mark.parametrize("wanted,expected", [
    ("[C] ANCILLARY", "[C] Ancilliary"),   # bot's spelling → sheet's spelling
    ("[C] ANCILLIARY", "[C] Ancilliary"),
    ("[d] rook", "[D] ROOK"),
    ("[D]  BASTION ", "[D] BASTION"),
    ("[U] MEDICAL", "[U] MEDICAL"),
    ("[U] RESEARCH", None),                 # genuinely missing
    ("J. COMMAND", None),                   # don't grab COMMAND for J. COMMAND
])
def test_tab_matching(wanted, expected):
    assert sheets._match_tab_title(wanted, TABS) == expected


@pytest.mark.parametrize("name", ["[C] ANCILLARY", "[C] Ancilliary", "[C] ANCILIARY", "ancillary"])
def test_every_spelling_counts_as_ancillary(name):
    assert sheets._is_ancillary(name) and sheets.is_sortable_tab(name)


async def test_misspelled_ancillary_tab_is_sorted(monkeypatch):
    values = grid(8, 10)
    put_section(values, 1, 1, ["RANK", "USERNAME", "LORE NAME", "EP", "TP", "MP"], [
        ["RCT", "r", "R R", "1", "0", "0"], ["", "", "", "", "", ""], ["PVT", "v", "V V", "2", "0", "0"],
    ])
    anc = FakeWorksheet("[C] ANCILLIARY", values)
    install_sheets(monkeypatch, anc)
    result = await sheets.sort_ranks()
    assert result == {"[C] ANCILLIARY": [("C2", "sorted (2 rows moved)")]}
    assert [anc.cell(r, 2) for r in (2, 3, 4)] == ["v", "r", ""]
    assert sheets.ancillary_sheet_name() == "[C] ANCILLIARY"
