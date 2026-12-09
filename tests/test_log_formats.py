"""Common ways people write logs — every one must be read correctly."""

import pytest

from models.player import ScanResult
from parser.log_parser import parse_logs
from services.scan_report import breakdown

CASES = [
 # (log text, expected [(username, lore, ep, tp, mp)])
 ("Username: Smaxhy\nLore name: Jessica Cruz\nEP: 2\nTP: 1", [("Smaxhy","Jessica Cruz",2,1,0)]),
 ("Username - Smaxhy\nLore - Jessica Cruz\nEP - 2\nTP - 1", [("Smaxhy","Jessica Cruz",2,1,0)]),
 ("Username: Smaxhy | Lore: Jessica Cruz | EP: 2 | TP: 1", [("Smaxhy","Jessica Cruz",2,1,0)]),
 ("Username: Smaxhy / Lore name: Jessica Cruz / EP: 2 / TP: 1", [("Smaxhy","Jessica Cruz",2,1,0)]),
 ("Username = Smaxhy\nEP = 2\nTP = 1", [("Smaxhy",None,2,1,0)]),
 ("Roblox: Smaxhy\nLore: Jessica Cruz\nEP: 2", [("Smaxhy","Jessica Cruz",2,0,0)]),
 ("Roblox Username: Smaxhy\nCharacter: Jessica Cruz\nEP: 2", [("Smaxhy","Jessica Cruz",2,0,0)]),
 ("RBLX: Smaxhy\nRP Name: Jessica Cruz\nEP: 2", [("Smaxhy","Jessica Cruz",2,0,0)]),
 ("Player: Smaxhy\nEP: 2", [("Smaxhy",None,2,0,0)]),
 ("Username: Smaxhy\nEP Earned: 2\nTP Earned: 1", [("Smaxhy",None,2,1,0)]),
 ("Username: Smaxhy\nEP gained: 2\nTP awarded: 1\nMP given: 1", [("Smaxhy",None,2,1,1)]),
 ("Username: Smaxhy\nEP x2\nTP x1", [("Smaxhy",None,2,1,0)]),
 ("Username: Smaxhy\nx2 EP\nx1 TP", [("Smaxhy",None,2,1,0)]),
 ("Username: Smaxhy\nEP: +2\nTP: +1", [("Smaxhy",None,2,1,0)]),
 ("Username: Smaxhy\nEP: 0.5\nTP: 1.5", [("Smaxhy",None,0.5,1.5,0)]),
 ("Username: Smaxhy\nEP:2 TP:1 MP:0", [("Smaxhy",None,2,1,0)]),
 ("Username: Smaxhy\n2EP 1TP", [("Smaxhy",None,2,1,0)]),
 ("Username: Smaxhy\n2EP/1TP", [("Smaxhy",None,2,1,0)]),
 ("Username: Smaxhy\nEP: 2, TP: 1", [("Smaxhy",None,2,1,0)]),
 ("Username: Smaxhy\nEP: -1", [("Smaxhy",None,-1,0,0)]),
 ("**Training Log**\nSmaxhy\nJessica Cruz\nEP: 2\nTP: 1", [("Smaxhy","Jessica Cruz",2,1,0)]),
 ("Rook Patrol Log\nSmaxhy\nEP 2", [("Smaxhy",None,2,0,0)]),
 ("Smaxhy\nJessica Cruz\n2 EP 1 TP", [("Smaxhy","Jessica Cruz",2,1,0)]),
 ("Jessica Cruz\nSmaxhy\nEP: 2", [("Smaxhy","Jessica Cruz",2,0,0)]),
 ("Username: Smaxhy\nLore Name: Jessica Cruz\nEP: 2\nProof: https://cdn.discordapp.com/x.png", [("Smaxhy","Jessica Cruz",2,0,0)]),
 ("• Username: Smaxhy\n• Lore: Jessica Cruz\n• EP: 2", [("Smaxhy","Jessica Cruz",2,0,0)]),
 ("Username:Smaxhy\nLorename:Jessica Cruz\nEP:2", [("Smaxhy","Jessica Cruz",2,0,0)]),
 ("USERNAME: Smaxhy\nLORE NAME: Jessica Cruz\nEP: 2", [("Smaxhy","Jessica Cruz",2,0,0)]),
 ("Username: Smaxhy (Jessica Cruz)\nEP: 2", [("Smaxhy (Jessica Cruz)",None,2,0,0)]),
 ("Username: Smaxhy\nEP: 2\nUsername: Foxy\nEP: 1 TP: 1", [("Smaxhy",None,2,0,0),("Foxy",None,1,1,0)]),
]


@pytest.mark.parametrize("text,want", CASES, ids=[c[0][:40] for c in CASES])
def test_log_format(text, want):
    assert [(l.username, l.lore_name, l.ep, l.tp, l.mp) for l in parse_logs(text)] == want


@pytest.mark.parametrize("text,names,stats", [
    ("Attendees: Smaxhy, Foxy, Redgatez\nEP: 2\nTP: 1", ["Smaxhy", "Foxy", "Redgatez"], (2, 1, 0)),
    ("Event: Raid\nAttendees (3): Smaxhy Foxy Redgatez\n2 EP", ["Smaxhy", "Foxy", "Redgatez"], (2, 0, 0)),
    ("Hosted by Max\nPlayers: Smaxhy and Foxy\nEP 1 TP 1", ["Smaxhy", "Foxy"], (1, 1, 0)),
])
def test_attendee_lists_give_everyone_the_logs_points(text, names, stats):
    logs = parse_logs(text)
    assert [l.username for l in logs] == names
    assert all((l.ep, l.tp, l.mp) == stats for l in logs)


@pytest.mark.parametrize("text", [
    "thanks for hosting! great session", "can someone check my ep pls", "I got 2 ep yesterday lol",
])
def test_chat_is_not_a_log(text):
    assert parse_logs(text) == []


def test_links_never_count_as_points():
    (log,) = parse_logs("Username: Smaxhy\nEP: 2\nProof: https://cdn.discordapp.com/ep5/tp9.png")
    assert (log.ep, log.tp) == (2, 0)


def test_name_pairs_on_one_line():
    for text in ("Smaxhy - Jessica Cruz\nEP: 2", "Jessica Cruz | Smaxhy\nEP 2"):
        (log,) = parse_logs(text)
        assert (log.username, log.lore_name) == ("Smaxhy", "Jessica Cruz")


# ── the scan breakdown ───────────────────────────────────────────────

def _result():
    r = ScanResult(channel_name="rook-logs")
    for user, ep, tp, mid in (("Smaxhy", 2, 1, 1), ("Foxy", 2, 0, 2), ("Smaxhy", 1, 0, 3)):
        r.credit_rows.append({"username": user, "ep": ep, "tp": tp, "mp": 0, "message_id": mid, "link": ""})
        r.ep_added += ep
        r.tp_added += tp
    r.already_processed = 3
    r.flags = [
        {"kind": "not_found", "message_id": 4, "link": "https://discord.com/channels/1/2/4",
         "text": "❌ Player not found — Username: **Ghost** — closest on sheet: **Ghostly**"},
        {"kind": "lore", "message_id": 5, "link": "",
         "text": "⚠️ Lore mismatch for **Bob** — Sheet: *Bob Jones* / Log: *Robert*"},
        {"kind": "over_limit", "message_id": 6, "link": "",
         "text": "🚫 **Al** — Rejected: EP: 9 exceeds the max of 5 per log. Please alert an NCO."},
        {"kind": "held", "message_id": 7, "link": "",
         "text": "🔒 **Locky** is rank-locked (pending review) — EP/TP/MP skipped."},
        {"kind": "unreadable", "message_id": 8, "link": "", "text": "❓ Couldn't read this log: “ep for all”"},
    ]
    r.new_flag_ids = [8]
    return r


def test_breakdown_layout():
    lines = breakdown(_result())
    assert lines[0] == "✅ **3 log(s) credited** to **2 player(s)** · EP +5 · TP +1 · MP +0"
    assert lines[1] == "⚠️ 3 need a look · ❓ 1 couldn't read · 🔒 1 skipped · ⏭️ 3 already counted"
    text = "\n".join(lines)
    assert "• **Smaxhy** — 2 logs · +3 EP +1 TP" in text and "• **Foxy** — 1 log · +2 EP" in text
    assert "**❌ Not on the sheet (1)**\n• **Ghost** — closest on sheet: **Ghostly** · [log](https://discord.com/channels/1/2/4)" in text
    assert "• **Bob** — sheet *Bob Jones*, log *Robert*" in text
    assert "• **Al** — EP: 9 (max 5 per log)" in text
    assert "• **Locky** — rank-locked (pending review)" in text


def test_breakdown_for_auto_scans_lists_only_new_problems():
    text = "\n".join(breakdown(_result(), only_new=True))
    assert "ep for all" in text and "Ghost" not in text and "already counted" not in text
