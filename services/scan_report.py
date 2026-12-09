"""
A clean, readable breakdown of a scan — used by /scan and by auto-scans.

    ✅ 6 logs credited to 4 players · EP +9 · TP +3 · MP +0
    ⚠️ 2 need a look · ❓ 1 couldn't read · ⏭️ 3 already counted

    **✅ Credited**
    • Smaxhy — 2 logs · +3 EP +1 TP
    • Foxy — 1 log · +2 EP

    **❌ Not on the sheet (1)**
    • Ghost — closest on sheet: Ghostly · log
    …
"""

from __future__ import annotations

import re

GROUPS = [
    ("not_found", "❌ Not on the sheet"),
    ("lore", "⚠️ Lore name doesn't match the sheet"),
    ("unreadable", "❓ Couldn't read the log"),
    ("over_limit", "🚫 Over the points limit"),
    ("held", "🔒 Skipped — rank lock / training ban"),
    ("excluded", "⏭️ Excluded from this scan"),
    ("error", "💥 Errors"),
]
NEEDS_A_LOOK = {"not_found", "lore", "unreadable", "over_limit", "error"}

_TIDY = {
    "not_found": [(r"^❌ Player not found — Username: ", "")],
    "lore": [(r"^⚠️ Lore mismatch for (\*\*.+?\*\*) — Sheet: (\*.*?\*) / Log: (\*.*?\*)$", r"\1 — sheet \2, log \3")],
    "unreadable": [(r"^❓ Couldn't read this log: ", "")],
    "over_limit": [(r"^🚫 (\*\*.+?\*\*) — Rejected: (.+?) exceeds the max of (\d+) per log\..*$", r"\1 — \2 (max \3 per log)")],
    "held": [(r"^[🔒🚫] (\*\*.+?\*\*) is (rank-locked|training banned)(.*?) — EP/TP/MP skipped\.$", r"\1 — \2\3")],
    "excluded": [(r"^⏭️ (.+?) excluded from this scan\.$", r"\1")],
}


def _points(ep, tp, mp) -> str:
    return " ".join(f"+{v:g} {k}" for k, v in (("EP", ep), ("TP", tp), ("MP", mp)) if v) or "+0"


def _tidy(kind: str, text: str) -> str:
    for pattern, repl in _TIDY.get(kind, []):
        text = re.sub(pattern, repl, text)
    return text


def breakdown(result, only_new: bool = False) -> list[str]:
    """
    Lines describing a scan. only_new (auto-scans): only logs flagged for the
    first time are listed, so a frequent scan doesn't repeat old problems.
    """
    # Credits, added up per player in the order they were first credited
    per: dict[str, dict] = {}
    for c in result.credit_rows:
        p = per.setdefault(c["username"].lower(), {"name": c["username"], "logs": 0, "ep": 0, "tp": 0, "mp": 0})
        p["logs"] += 1
        p["ep"] += c["ep"]
        p["tp"] += c["tp"]
        p["mp"] += c["mp"]

    flags = result.flags
    if only_new:
        new = set(result.new_flag_ids)
        flags = [f for f in flags if f["message_id"] in new or (f["kind"] == "error" and f["message_id"] is None)]

    lines = []
    if per:
        lines.append(f"✅ **{len(result.credit_rows)} log(s) credited** to **{len(per)} player(s)** · "
                     f"EP +{result.ep_added:g} · TP +{result.tp_added:g} · MP +{result.mp_added:g}")
    else:
        lines.append("✅ No new logs credited")
    counts = [
        (sum(1 for f in flags if f["kind"] in NEEDS_A_LOOK and f["kind"] != "unreadable"), "⚠️", "need a look"),
        (sum(1 for f in flags if f["kind"] == "unreadable"), "❓", "couldn't read"),
        (sum(1 for f in flags if f["kind"] == "held"), "🔒", "skipped"),
        (0 if only_new else result.already_processed, "⏭️", "already counted"),
    ]
    summary = " · ".join(f"{e} {n} {label}" for n, e, label in counts if n)
    if summary:
        lines.append(summary)

    if per:
        lines += ["", "**✅ Credited**"]
        for p in per.values():
            lines.append(f"• **{p['name']}** — {p['logs']} log{'s' if p['logs'] != 1 else ''} · "
                         f"{_points(p['ep'], p['tp'], p['mp'])}")

    for kind, label in GROUPS:
        items = [f for f in flags if f["kind"] == kind]
        if not items:
            continue
        lines += ["", f"**{label} ({len(items)})**"]
        for f in items:
            link = f" · [log]({f['link']})" if f.get("link") else ""
            lines.append(f"• {_tidy(kind, f['text'])}{link}")
    return lines
