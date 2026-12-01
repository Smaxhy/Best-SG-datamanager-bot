"""
/sortranks — put Rook, Bastion and Ancillary in rank order and close up gaps.

LCPL at the top, then PFC, PVT, RCT. Empty rows are filled by moving the
players below them up. Each player's whole line moves (name, lore name,
points, checkboxes, anything else in the table). Players of the same rank
keep their current order. This also happens automatically after /promote,
/fieldpromo, transfers and /addlog.
"""

from __future__ import annotations

import discord
from discord import app_commands

from commands.scan import _send, chunk_lines, has_required_role
from services import database_service as db
from services import sheets_service as sheets


def format_results(results: dict) -> list[str]:
    lines = []
    for tab, outcomes in results.items():
        if not outcomes:
            lines.append(f"⚪ **{tab}** — no player tables found")
            continue
        for cell, outcome in outcomes:
            where = f"**{tab}**" + (f" table at {cell}" if cell else "")
            if outcome.startswith("sorted"):
                lines.append(f"↕️ {where} — {outcome}")
            elif outcome == "already sorted":
                lines.append(f"✅ {where} — already in order")
            else:
                lines.append(f"⏭️ {where} — {outcome.split(': ', 1)[-1]}")
    return lines


def register(tree: app_commands.CommandTree, bot: discord.Client) -> None:

    @tree.command(name="sortranks", description="Sort Rook, Bastion & Ancillary by rank (LCPL→RCT) and close gaps")
    async def sortranks_command(interaction: discord.Interaction):
        if not has_required_role(interaction):
            await interaction.response.send_message(
                "❌ You do not have permission to use this command.", ephemeral=True
            )
            return
        await interaction.response.defer()
        results = await sheets.sort_ranks()
        await db.log_command(
            interaction.user.id, str(interaction.user), "sortranks",
            details="; ".join(f"{t}: {', '.join(o for _, o in outs)}" for t, outs in results.items())[:400],
            channel_name=getattr(interaction.channel, "name", None),
        )
        header = "**↕️ Sort ranks** — LCPL → PFC → PVT → RCT, gaps closed"
        for chunk in chunk_lines(header, format_results(results)):
            await _send(interaction, chunk)
