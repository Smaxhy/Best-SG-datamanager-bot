"""
/deathlog command — remove a player from ALL sheets they appear in.

Usage:  /deathlog username:Smaxhy
"""

from __future__ import annotations

import discord
from discord import app_commands

import config
from services import sheets_service as sheets
from services import database_service as db
from services import role_service


def _has_permission(interaction: discord.Interaction) -> bool:
    if interaction.guild is None:
        return False
    role_ids = {r.id for r in interaction.user.roles}
    return (
        config.DATA_MANAGER_ROLE_ID in role_ids
        or config.STAFF_ROLE_ID in role_ids
        or config.NCO_ROLE_ID in role_ids
    )


def register(tree: app_commands.CommandTree, bot: discord.Client) -> None:

    @tree.command(name="deathlog", description="Remove a player from all sheets (death/discharge)")
    @app_commands.describe(username="The player's in-game username or lore name")
    async def deathlog_command(
        interaction: discord.Interaction,
        username: str,
    ):
        if not _has_permission(interaction):
            await interaction.response.send_message(
                "❌ You do not have permission to use this command.",
                ephemeral=True,
            )
            return

        await interaction.response.defer()

        # Exact username, or a full lore name that belongs to one player only
        rows = await sheets.find_all_player_rows(username)

        if not rows:
            owners = await sheets.lore_name_owners(username)
            if len(owners) > 1:
                await interaction.followup.send(
                    f"⚠️ **{username}** is the lore name of several players ({', '.join(owners)}). "
                    "Run `/deathlog` with their exact username."
                )
            else:
                await interaction.followup.send(f"❌ Player **{username}** not found in any sheet.")
            return

        locations = [
            f"• **{p.username}** ({p.lore_name}) — {p.sheet_name} row {p.row_index} "
            f"[{p.rank}] EP:{p.ep} TP:{p.tp} MP:{p.mp}"
            for p in rows
        ]
        view = ConfirmDeathlog(interaction.user.id, username, rows)
        await interaction.followup.send(
            f"💀 About to remove **{rows[0].username}** from **{len(rows)}** place(s):\n"
            + "\n".join(locations)
            + "\n\nPress **Remove** to confirm.",
            view=view,
        )


class ConfirmDeathlog(discord.ui.View):
    def __init__(self, invoker_id: int, typed: str, rows):
        super().__init__(timeout=5 * 60)
        self.invoker_id, self.typed, self.rows = invoker_id, typed, rows

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.invoker_id:
            await interaction.response.send_message(
                "❌ Only the person who ran `/deathlog` can confirm it.", ephemeral=True)
            return False
        return True

    def _done(self):
        for item in self.children:
            item.disabled = True
        self.stop()

    @discord.ui.button(label="Remove", style=discord.ButtonStyle.danger)
    async def remove_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self._done()
        await interaction.response.edit_message(view=self)
        rows = self.rows

        removed = await sheets.remove_player_rows(rows)

        sheets_hit = ", ".join(sorted({p.sheet_name for p in rows}))
        await db.log_command(
            interaction.user.id, str(interaction.user), "deathlog",
            details=f"{rows[0].username} removed from {removed} location(s): {sheets_hit}",
            channel_name=getattr(interaction.channel, "name", None),
        )

        embed = discord.Embed(
            title="💀 Player Removed (Deathlog)",
            description=(
                f"**{rows[0].username}** has been wiped from **{removed}** location(s).\n\n"
                + "\n".join(f"• {p.sheet_name}" for p in rows)
            ),
            colour=discord.Colour.dark_red(),
        )
        embed.add_field(name="By", value=interaction.user.mention)
        await interaction.followup.send(embed=embed)
        # Off the sheet → their rank/unit/squad roles go too
        await role_service.report(interaction, sorted({p.username for p in rows}), f"/deathlog by {interaction.user}")

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.grey)
    async def cancel_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self._done()
        await interaction.response.edit_message(
            content=(interaction.message.content if interaction.message else "") + "\n\n✋ Cancelled — nobody removed.",
            view=self,
        )
