"""
Dropdown options for commands, built from /settings (ranks, tabs, squads), so
each server's bot shows its own. Commands are re-registered when these settings
change. Discord allows at most 25 options per dropdown.
"""

from __future__ import annotations

import re

from discord import app_commands

import config
from services import sheets_service as sheets


def tab_label(tab: str) -> str:
    """"[D] ROOK" → "Rook", "DEVICE WIELDERS" → "Device Wielders"."""
    name = re.sub(r"^\s*\[[^\]]*\]\s*", "", tab).strip() or tab
    return name.title() if name.isupper() else name


def _limit(options: list) -> list:
    return options[:25] or [app_commands.Choice(name="(none set up)", value="")]


def ranks_low_to_high() -> list[str]:
    return sorted(sheets.RANK_ORDER, key=sheets.RANK_ORDER.get, reverse=True)


def rank_choices() -> list:
    return _limit([app_commands.Choice(name=r, value=r) for r in ranks_low_to_high()])


def squad_tabs() -> list[str]:
    """Unit tabs with squads that players get promoted into (Rook, Bastion by default)."""
    return [t for t in sheets.SUBDIVISION_MAP if sheets._unit_of(t) and not sheets._is_ancillary(t)]


def detachment_choices() -> list:
    return _limit([app_commands.Choice(name=tab_label(t), value=t) for t in squad_tabs()])


def squad_choices(tabs: list[str] | None = None) -> list:
    out, seen = [], set()
    for tab in (tabs if tabs is not None else list(sheets.SUBDIVISION_MAP)):
        for squad in sheets.SUBDIVISION_MAP.get(tab, {}):
            if squad not in seen:
                seen.add(squad)
                out.append(app_commands.Choice(name=f"{squad} ({tab_label(tab)})", value=squad))
    return _limit(out)


def squads_of(tab: str) -> set[str]:
    return set(sheets.SUBDIVISION_MAP.get(tab, {}))


def sheet_choices() -> list:
    return _limit([app_commands.Choice(name=tab_label(t), value=t) for t in config.DETACHMENT_SHEETS])
