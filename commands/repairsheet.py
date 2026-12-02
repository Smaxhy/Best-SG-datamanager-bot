"""
/repairsheet — tidy up Ancillary, Rook and Bastion (no other tabs):

1. Text "TRUE"/"FALSE" in checkbox columns back into real checkboxes, and
   text numbers in EP/TP/MP back into numbers (only cells that are text).
2. Sort every player table by rank — LCPL, PFC, PVT, RCT — and fill empty
   rows by moving the players below them up, each player's whole line
   (name, lore, points, checkboxes…) moving together. Same as /sortranks.
3. With formatting:True, restyle rows that look different from the rest of
   their table (e.g. plain Arial rows) to match the usual style.
"""

from __future__ import annotations

import discord
from discord import app_commands

from commands.scan import _send, chunk_lines, has_required_role
from commands.sortranks import format_results
from services import database_service as db
from services import sheets_service as sheets


def register(tree: app_commands.CommandTree, bot: discord.Client) -> None:

    @tree.command(name="repairsheet", description="Fix Ancillary/Rook/Bastion: checkboxes, numbers, rank order, gaps")
    @app_commands.describe(formatting="Also restyle rows that look different from the rest of their table")
    async def repairsheet_command(interaction: discord.Interaction, formatting: bool = False):
        if not has_required_role(interaction):
            await interaction.response.send_message(
                "❌ You do not have permission to use this command.", ephemeral=True
            )
            return

        await interaction.response.defer()
        lines = []

        # 1. Checkboxes / numbers stored as text
        fixed = await sheets.repair_sheet_types()
        for tab, count in fixed.items():
            if count < 0:
                lines.append(f"⚠️ **{tab}** — couldn't be read or written, check the logs")
            elif count:
                lines.append(f"✅ **{tab}** — {count} checkbox/number cell{'s' if count != 1 else ''} fixed")
        total = sum(c for c in fixed.values() if c > 0)
        if not total:
            lines.append("✅ Checkboxes and numbers are all the right type.")

        # 2. Rank order + close gaps (after step 1, so lines move with real ticks/numbers)
        sort_results = await sheets.sort_ranks()
        lines.extend(format_results(sort_results))

        # 3. Optional: make odd-looking rows match their table
        if formatting:
            restyled = await sheets.repair_row_formatting()
            any_rows = False
            for tab, rows in restyled.items():
                if rows:
                    any_rows = True
                    shown = ", ".join(str(r) for r in rows[:25]) + (" …" if len(rows) > 25 else "")
                    lines.append(f"🎨 **{tab}** — restyled row{'s' if len(rows) != 1 else ''} {shown}")
            if not any_rows:
                lines.append("🎨 Every player row already matches its table's style.")

        sorted_tables = sum(1 for outs in sort_results.values() for _, o in outs if o.startswith("sorted"))
        await db.log_command(
            interaction.user.id, str(interaction.user), "repairsheet",
            details=f"{total} cells fixed, {sorted_tables} tables sorted",
            channel_name=getattr(interaction.channel, "name", None),
        )
        for chunk in chunk_lines("**🧰 Sheet repair** — Ancillary, Rook & Bastion", lines):
            await _send(interaction, chunk)
